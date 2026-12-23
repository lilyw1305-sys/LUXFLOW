"""Compile project-owned animation programs into bounded NumPy operations."""

import ast
from dataclasses import dataclass
from math import pi, tau
import operator
import re

import numpy as np


SOURCE = "procedural"
MAX_PARAMETERS = 16
MAX_CODE = 12_000
MAX_COST = 600
_LIMIT = 1_000_000
_ID = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")
_INPUTS = ("x", "y", "u", "i", "t", "p", "seed")
_CONSTANTS = {"pi": pi, "tau": tau}


def _unit(value):
    return np.clip(value, 0, 1)


def _divide(a, b):
    return np.divide(a, b, out=np.zeros(np.broadcast_shapes(np.shape(a), np.shape(b))), where=np.abs(b) > 1e-9)


def _modulo(a, b):
    return np.remainder(a, b, out=np.zeros(np.broadcast_shapes(np.shape(a), np.shape(b))), where=np.abs(b) > 1e-9)


def _smoothstep(left, right, value):
    ratio = np.where(np.abs(right - left) > 1e-9, _unit(_divide(value - left, right - left)), value >= right)
    return ratio * ratio * (3 - 2 * ratio)


def _rgb(r, g, b):
    return np.stack(np.broadcast_arrays(r, g, b), axis=-1)


def _hsv(h, s, v):
    hue = (np.asarray(h)[..., None] * 6 + np.array([5, 3, 1])) % 6
    return (1 - _unit(np.asarray(s)[..., None]) * _unit(np.minimum(hue, 4 - hue))) * _unit(np.asarray(v)[..., None])


def _mix(a, b, weight):
    return a + (b - a) * _unit(weight)


def _hash(value):
    return np.remainder(np.sin(value * 12.9898 + 78.233) * 43758.5453, 1)


_FUNCTIONS = {
    "abs": ("S", "S", np.abs), "sqrt": ("S", "S", lambda x: np.sqrt(np.maximum(0, x))),
    "sin": ("S", "S", np.sin), "cos": ("S", "S", np.cos), "atan2": ("SS", "S", np.arctan2),
    "hypot": ("SS", "S", np.hypot), "exp": ("S", "S", lambda x: np.exp(np.clip(x, -32, 13))),
    "floor": ("S", "S", np.floor), "fract": ("S", "S", lambda x: x % 1), "hash": ("S", "S", _hash),
    "min": ("SS", "S", np.minimum), "max": ("SS", "S", np.maximum), "clamp": ("S", "S", _unit),
    "step": ("SS", "S", lambda edge, x: np.asarray(x) >= edge), "smoothstep": ("SSS", "S", _smoothstep),
    "rgb": ("SSS", "C", _rgb), "hsv": ("SSS", "C", _hsv), "mix": ("AAS", "A", _mix),
}
_BINARY = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: _divide, ast.Mod: _modulo,
           ast.Pow: np.float_power}
_COMPARISONS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
                ast.Eq: operator.eq, ast.NotEq: operator.ne}
_RESERVED = set(_INPUTS) | _CONSTANTS.keys() | _FUNCTIONS.keys() | {"range"}


def _object(data, required, optional=()):
    if not isinstance(data, dict) or not set(required) <= data.keys() <= (set(required) | set(optional)):
        raise ValueError("效果定义字段不符，应包含 " + "、".join(required) + "。")


def _number(value) -> bool:
    return type(value) in (int, float) and -_LIMIT <= value <= _LIMIT


def _color(value) -> bool:
    return isinstance(value, str) and bool(_COLOR.fullmatch(value))


def _rgb_literal(value: str) -> np.ndarray:
    return np.array([int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)])


def parameter_values(parameters: dict, values: dict | None = None) -> dict:
    if values is None:
        values = {}
    if not isinstance(values, dict) or values.keys() - parameters.keys():
        raise ValueError("自定义效果使用了未声明的可调参数。")
    result = {}
    for name, spec in parameters.items():
        value = values.get(name, spec["default"])
        valid = _color(value) if spec["type"] == "color" else _number(value) and spec["min"] <= value <= spec["max"]
        if not valid:
            raise ValueError(f"「{spec['label']}」超出允许范围或格式无效。")
        result[name] = value.upper() if isinstance(value, str) else value
    return result


def _parameter_types(parameters: dict) -> dict:
    if not isinstance(parameters, dict) or len(parameters) > MAX_PARAMETERS:
        raise ValueError(f"自定义效果最多支持 {MAX_PARAMETERS} 个参数。")
    types = {}
    for key, spec in parameters.items():
        if not isinstance(key, str) or not _ID.fullmatch(key) or key in _RESERVED | {"out", "alpha"} or not isinstance(spec, dict):
            raise ValueError("可调参数须使用未被占用的小写英文名。")
        kind = spec.get("type")
        if kind not in ("number", "color"):
            raise ValueError("效果参数支持数值和颜色。")
        bounds = ("min", "max") if kind == "number" else ()
        _object(spec, ("type", "label", "default", *bounds))
        label = spec["label"]
        if (not isinstance(label, str) or not label.strip() or len(label) > 40
                or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in label)):
            raise ValueError("参数名称须为 1–40 个有效字符。")
        if kind == "number" and (not _number(spec["min"]) or not _number(spec["max"]) or spec["min"] >= spec["max"]):
            raise ValueError(f"「{label}」的数值范围无效。")
        types[key] = "S" if kind == "number" else "C"
    parameter_values(parameters)
    return types


def _channel(value):
    return np.asarray(value)[..., None]


def _limit(value):
    return np.clip(np.nan_to_num(value, nan=0.0, posinf=_LIMIT, neginf=-_LIMIT), -_LIMIT, _LIMIT)


class _Compiler:
    def __init__(self, types):
        self.types = types | dict.fromkeys((*_INPUTS, *tuple(_CONSTANTS)), "S")
        self.readonly = _RESERVED - set(_INPUTS)
        self.assigned = set()
        self.cost = 0
        self.uses_wiring = False

    @staticmethod
    def _fail(node, reason):
        raise ValueError(f"效果程序第 {getattr(node, 'lineno', 1)} 行：{reason}")

    def _step(self, node):
        self.cost += 1
        if self.cost > MAX_COST:
            self._fail(node, "计算量超过单个效果片段的预算。请减少循环次数或简化计算。")

    def expression(self, node):
        if not isinstance(node, (ast.Constant, ast.Name)):
            self._step(node)
        if isinstance(node, ast.Constant):
            if _number(node.value):
                return "S", lambda env: node.value
            if _color(node.value):
                value = _rgb_literal(node.value)
                return "C", lambda env: value
        elif isinstance(node, ast.Name) and node.id in self.types:
            self.uses_wiring |= node.id == "u" and "u" not in self.assigned
            return self.types[node.id], lambda env: env[node.id]
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Not)):
            kind, expr = self.expression(node.operand)
            if isinstance(node.op, ast.Not):
                if kind != "S":
                    self._fail(node, "条件须为数值。")
                return "S", lambda env: np.logical_not(expr(env))
            return kind, (lambda env: -expr(env)) if isinstance(node.op, ast.USub) else expr
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            a_kind, a = self.expression(node.left)
            b_kind, b = self.expression(node.right)
            function = _BINARY[type(node.op)]
            if a_kind != b_kind:
                if a_kind == "S":
                    original = a
                    a = lambda env: _channel(original(env))
                else:
                    original = b
                    b = lambda env: _channel(original(env))
            return ("C" if "C" in (a_kind, b_kind) else "S"), lambda env: _limit(function(a(env), b(env)))
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _COMPARISONS:
            a_kind, a = self.expression(node.left)
            b_kind, b = self.expression(node.comparators[0])
            if a_kind != "S" or b_kind != "S":
                self._fail(node, "比较运算需要两个数值。")
            function = _COMPARISONS[type(node.ops[0])]
            return "S", lambda env: function(a(env), b(env))
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            operands = [self.expression(item) for item in node.values]
            if any(kind != "S" for kind, _ in operands):
                self._fail(node, "条件须为数值。")
            logic = np.logical_and if isinstance(node.op, ast.And) else np.logical_or

            def evaluate(env):
                result = operands[0][1](env)
                for _, item in operands[1:]:
                    result = logic(result, item(env))
                return result

            return "S", evaluate
        elif isinstance(node, ast.IfExp):
            cond_kind, condition = self.expression(node.test)
            a_kind, a = self.expression(node.body)
            b_kind, b = self.expression(node.orelse)
            if cond_kind != "S" or a_kind != b_kind:
                self._fail(node, "条件须为数值，且两个分支都须返回相同类型。")
            return a_kind, lambda env: np.where(_channel(condition(env)) if a_kind == "C" else condition(env), a(env), b(env))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS:
            types, result, function = _FUNCTIONS[node.func.id]
            if node.keywords or len(node.args) != len(types):
                self._fail(node, f"{node.func.id} 需要 {len(types)} 个位置参数。")
            operands = [self.expression(arg) for arg in node.args]
            first = operands[0][0]
            if any(found != (first if expected == "A" else expected) for (found, _), expected in zip(operands, types)):
                self._fail(node, f"{node.func.id} 的数值或颜色输入类型不匹配。")
            color_mix = result == "A" and first == "C"
            kind = first if result == "A" else result

            def evaluate(env):
                values = [item(env) for _, item in operands]
                if color_mix:
                    values[-1] = _channel(values[-1])
                return function(*values)

            return kind, evaluate
        self._fail(node, "不支持此表达式或变量尚未定义。")

    def statements(self, statements, instructions):
        for node in statements:
            self._step(node)
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = self._writable(node.targets[0])
                kind, expr = self.expression(node.value)
                self.types[name] = kind
                self.assigned.add(name)
                instructions.append((name, expr))
            elif isinstance(node, ast.For):
                name = self._writable(node.target)
                loop = node.iter
                if (node.orelse or not isinstance(loop, ast.Call) or not isinstance(loop.func, ast.Name)
                        or loop.func.id != "range" or loop.keywords or len(loop.args) != 1
                        or not isinstance(loop.args[0], ast.Constant) or type(loop.args[0].value) is not int
                        or not 1 <= loop.args[0].value <= 16):
                    self._fail(node, "请使用 for 名称 in range(1–16 的整数)。")
                for index in range(loop.args[0].value):
                    self._step(node)
                    self.types[name] = "S"
                    self.assigned.add(name)
                    instructions.append((name, lambda env, i=index: i))
                    self.statements(node.body, instructions)
            else:
                self._fail(node, "仅支持变量赋值和固定次数的 for。条件请用 A if 条件 else B。")

    def _writable(self, name):
        if not isinstance(name, ast.Name) or not _ID.fullmatch(name.id):
            self._fail(name, "每次赋值须指定一个小写英文变量。")
        if name.id in self.readonly:
            self._fail(name, f"{name.id} 是内置函数或常量，请另取变量名。")
        return name.id


@dataclass(frozen=True)
class CompiledEffect:
    parameters: dict
    instructions: tuple
    uses_wiring: bool
    has_alpha: bool

    def render(self, values, x, y, u, i, t, p, seed):
        env = _CONSTANTS | dict(zip(_INPUTS, (x, y, u, i, t, p, seed)))
        for name, value in values.items():
            env[name] = _rgb_literal(value) if isinstance(value, str) else value
        with np.errstate(all="ignore"):
            for name, expression in self.instructions:
                env[name] = expression(env)
        opacity = _unit(_limit(_channel(env["alpha"]))) if self.has_alpha else 1
        return _unit(_limit(env["out"])) * 255, opacity


def compile_effect(definition) -> CompiledEffect:
    _object(definition, ("version", "code"), ("parameters",))
    if type(definition["version"]) is not int or definition["version"] != 1:
        raise ValueError("不支持的自定义效果版本。")
    code = definition["code"]
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE or any(0xD800 <= ord(c) <= 0xDFFF for c in code):
        raise ValueError(f"效果程序不能为空且须在 {MAX_CODE:,} 字符内。")
    parameters = definition.get("parameters", {})
    compiler = _Compiler(_parameter_types(parameters))
    instructions = []
    try:
        tree = ast.parse(code, mode="exec")
        compiler.statements(tree.body, instructions)
    except SyntaxError as error:
        raise ValueError(f"效果程序第 {error.lineno or 1} 行语法无效。") from error
    except RecursionError as error:
        raise ValueError("效果程序嵌套过深。") from error
    if compiler.types.get("out") != "C":
        raise ValueError("效果程序须用 out 输出颜色，例如 out = rgb(1, 0, 0)。")
    alpha = compiler.types.get("alpha")
    if alpha is not None and alpha != "S":
        raise ValueError("alpha 须为 0–1 的数值。")
    return CompiledEffect(parameters, tuple(instructions), compiler.uses_wiring, alpha is not None)


def validate_parameters(params: dict) -> CompiledEffect:
    _object(params, ("definition",), ("values", "pixel_fill", "fade_curve"))
    if "values" in params and not isinstance(params["values"], dict):
        raise ValueError("自定义效果的 values 须为对象。")
    program = compile_effect(params["definition"])
    parameter_values(program.parameters, params.get("values", {}))
    return program
