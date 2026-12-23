"""Self-contained reference installation. The front axle is on the left of the stage."""

from copy import deepcopy

from .layout import generate_grid
from .models import Clip, Layout, PlayerConfig, Preset, Program, Project
from .procedural import SOURCE

_FRONT = ("左前轮屏", "右前轮屏")
_REAR = ("左后轮屏", "右后轮屏")
_FRONT_LINKS = ("左前半轴", "右前半轴")
_REAR_LINKS = ("左后半轴", "右后半轴")
_BLUE = ("#0751FF", "#00DCFF")
_AMBER = ("#FF4108", "#FFBE34")
_GREEN = ("#00A566", "#41FFAC")


def _chassis_layout() -> Layout:
    layout = Layout(name="底盘能量流 · 车头在左", grid_mm=5.0)
    for n, name in enumerate(("动力总成", *_FRONT, *_REAR), 1):
        layout.players.append(PlayerConfig(number=str(n), name=name))

    def panel(name, x, y, columns, rows, controller, port):
        pitch = layout.grid_mm
        wheel = controller != 1
        fixture, points = generate_grid(rows, columns, pitch, pitch, origin=(x * pitch, y * pitch),
                                        name=name, direction="columns" if columns < rows else "rows",
                                        serpentine=not wheel)
        layout.fixtures.append(fixture)
        if wheel:
            # A wheel is one continuous surface. Each DATA cable starts a new
            # three-row snake on its own left edge, independently of the others.
            for row in range(1, rows, 3):
                section = slice(row * columns, (row + 1) * columns)
                points[section] = reversed(points[section])
        for offset, point in enumerate(points):
            output = 1 + offset // (columns * 3) if wheel else port
            config = layout.players[controller - 1].ports[output - 1]
            config.pixel_count += 1
            point.controller, point.port, point.index = str(controller), str(output), config.pixel_count
        layout.points.extend(points)

    panel("发动机", 72, 49, 22, 20, 1, 1)
    panel("电池包", 157, 51, 32, 16, 1, 2)
    panel("后驱电机", 252, 49, 22, 20, 1, 3)
    # The fourth output chains six double strips, in this exact physical order.
    panel(_FRONT_LINKS[0], 82, 14, 2, 34, 1, 4)
    panel(_FRONT_LINKS[1], 82, 70, 2, 34, 1, 4)
    panel("发电母线", 97, 58, 58, 2, 1, 4)
    panel("驱动母线", 191, 58, 58, 2, 1, 4)
    panel(_REAR_LINKS[0], 262, 14, 2, 34, 1, 4)
    panel(_REAR_LINKS[1], 262, 70, 2, 34, 1, 4)
    for index, group in enumerate((*_FRONT, *_REAR)):
        panel(group, 180 * (index // 2), 106 * (index % 2), 166, 12, index + 2, 1)
    return layout


def _number(label, default, low, high):
    return {"label": label, "type": "number", "default": default, "min": low, "max": high}


def _preset(name, code, palette=_BLUE, **knobs):
    definition = {
        "version": 1,
        "code": code.strip(),
        "parameters": {
            "base": {"label": "主色", "type": "color", "default": palette[0]},
            "light": {"label": "高光", "type": "color", "default": palette[1]},
            **knobs,
        },
    }
    return Preset(name=name, effect=SOURCE, params={"definition": definition, "values": {}})


def _library():
    # All default temporal frequencies complete integral cycles in 12 seconds.
    # x = 0 and x = 1 are adjacent physical columns on the wrapped rim.
    wheel = _preset("轮毂 · 双刃滚动", """
angle = x * 165 / 166 + t * rpm / 60 + 0.04 * sin(tau * t / 6)
rim = abs(2 * y - 1)
phase = fract(angle * 7 - rim * 0.20)
blade = smoothstep(0, 0.055, phase) * exp(-5 * phase)
edge = exp(-650 * (phase - 0.32) ** 2)
arc = (0.5 + 0.5 * cos(tau * angle * 2)) ** 4
rail = step(0.95, rim) * (0.28 + 0.65 * arc)
out = base * (0.13 + 0.7 * blade + rail) + light * (blade + 0.53 * edge + rail * 0.38) + "#FFFFFF" * blade * arc
""", rpm=_number("转速（转/分）", 20, -90, 90))

    flow = _preset("能量流 · 双线脉冲", """
distance = abs(2 * y - 1) if axle > 0 else x
phase = fract(t * speed - distance * density * direction + 0.06)
beam = smoothstep(0, 0.065, phase) * exp(-5.2 * phase)
out = base * (0.34 + beam) + light * beam * 1.25 + "#FFFFFF" * beam ** 3
""", speed=_number("脉冲频率（Hz）", 1.5, 0, 5), density=_number("波数", 3, 1, 8),
                   direction=_number("方向（负值反向）", 1, -1, 1), axle=_number("对称半轴（1 开）", 0, 0, 1))

    engine = _preset("发动机 · 四缸点火", """
bank = floor(x * 3.99)
phase = fract(t * speed - (0.5 if bank == 1 else 0.25 if bank == 2 else 0.75 if bank == 3 else 0))
stroke = 0.48 - 0.34 * cos(tau * phase)
fire = max(exp(-7 * phase), smoothstep(0.92, 1, phase))
piston = exp(-120 * (y - stroke) ** 2)
column = floor(x * 21 + 0.5)
body = 0.18 if column == 5 or column == 10 or column == 16 else 1
out = body * (base * (0.29 + fire + 0.26 * step(y, stroke)) + light * (piston + fire) + "#FFF1C8" * piston * fire)
""", _AMBER, speed=_number("点火循环（Hz）", 1, 0, 4))

    battery = _preset("电池包 · 八组电芯", """
column = floor(x * 31 + 0.5)
cell = floor(column / 4)
gap = 0.12 if column % 4 == 0 else 1
phase = fract(t * speed - direction * cell / 8)
wave = smoothstep(0, 0.12, phase) * exp(-3.5 * phase)
bar = 1 if abs(2 * y - 1) < 0.91 else 0.45
out = gap * bar * (base * (0.45 + wave) + light * (0.15 + wave) + "#FFFFFF" * wave ** 3)
""", speed=_number("扫光频率（Hz）", 0.75, 0, 4), direction=_number("充放电方向", 1, -1, 1))

    motor = _preset("后驱电机 · 旋转磁场", """
radius = hypot(x - 0.5, y - 0.5) * 2
angle = atan2(y - 0.5, x - 0.5)
coil = (0.5 + 0.5 * cos(6 * angle - tau * speed * t + 2 * radius)) ** 3
rotor = exp(-25 * radius ** 2)
ring = exp(-35 * (radius - 0.74) ** 2)
out = base * (0.22 + ring * 0.75 + coil * 0.4) + light * (rotor + coil * ring) + "#FFFFFF" * (0.6 * rotor + 0.42 * coil * ring)
""", speed=_number("磁场频率（Hz）", 3, -8, 8))
    return wheel, flow, engine, battery, motor


def build_chassis_project() -> Project:
    """Build fresh, editable fixtures and programs without files or network requests."""
    wheel, flow, engine, battery, motor = _library()
    project = Project(name="汽车底盘能量流", layout=_chassis_layout(), presets=[wheel, flow, engine, battery, motor])
    for mode in ("纯电", "混动", "燃油", "动能回收"):
        program = Program(name=mode, duration_ms=12_000, fps=30)
        project.programs.append(program)

        def add(preset, name, groups, palette, *, opacity=1.0, **values):
            params = deepcopy(preset.params)
            params["values"] = dict(base=palette[0], light=palette[1], **values)
            program.clips.append(Clip(name=name, source=SOURCE, params=params, target_groups=list(groups),
                                      duration_ms=program.duration_ms, until_end=True, opacity=opacity))

        combustion = mode in ("混动", "燃油")
        recovery = mode == "动能回收"
        electric = mode != "燃油"
        power = _GREEN if recovery else _BLUE
        if combustion:
            add(engine, "四缸顺序点火", ["发动机"], _AMBER)
            add(flow, "发动机 → 前轮", _FRONT_LINKS, _AMBER, axle=1, density=2)
        if mode == "混动":
            add(flow, "发动机 → 电池母线", ["发电母线"], _AMBER)
        if electric:
            direction = -1 if recovery else 1
            add(battery, "电芯回充" if recovery else "电芯放电", ["电池包"], power, direction=direction)
            add(motor, "发电回馈" if recovery else "电机驱动", ["后驱电机"], power)
            add(flow, "电机 → 电池" if recovery else "电池 → 电机", ["驱动母线"], power, direction=direction)
            add(flow, "后轮 → 电机" if recovery else "电机 → 后轮", _REAR_LINKS, power,
                direction=direction, axle=1, density=2)
        for group in (*_FRONT, *_REAR):
            driven = combustion if group in _FRONT else electric
            palette = _AMBER if combustion and (group in _FRONT or not electric) else power
            add(wheel, "轮毂滚动" if driven else "随动轮", [group], palette,
                opacity=1.0 if driven else 0.43, rpm=15 if recovery else 20)

        active = {group for clip in program.clips for group in clip.target_groups}
        idle = [fixture.name for fixture in project.layout.fixtures if fixture.name not in active]
        if idle:
            program.clips.append(Clip(name="待机轮廓", target_groups=idle, params={"color": "#203449"},
                                      duration_ms=program.duration_ms, until_end=True))
    return project
