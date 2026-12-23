from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from hashlib import blake2s
from typing import TYPE_CHECKING, Protocol

import numpy as np

from .hardware import pixel_address, pixel_address_sort_key
from .models import MAX_DURATION_MS, first_frame_at_or_after
from .procedural import SOURCE as PROCEDURAL, parameter_values, validate_parameters

if TYPE_CHECKING:
    from .models import Clip, Layout, Program


EFFECTS = {
    "solid": "纯色",
    "breath": "呼吸",
    "blink": "闪烁",
    "flow": "流水",
    "chase": "追逐",
    "rainbow": "彩虹",
    "gradient": "渐变",
    "ripple": "波纹",
    "sparkle": "随机闪点",
}

_BASE_COLOR = "#00D9FF"
_DARK = "#000000"
_SECOND_COLOR = "#883BFA"
_EFFECT_DEFAULTS = {
    "solid": {"color": _BASE_COLOR},
    "breath": {"color": _BASE_COLOR, "color2": _DARK, "speed": 0.75},
    "blink": {"color": _BASE_COLOR, "color2": _DARK, "speed": 2.0, "width": 0.5},
    "flow": {"color": _BASE_COLOR, "color2": _DARK, "speed": 0.75, "direction": 0.0, "width": 0.4},
    "chase": {"color": _BASE_COLOR, "color2": _DARK, "speed": 1.0, "direction": 0.0, "width": 0.33},
    "rainbow": {"speed": 0.25, "direction": 0.0},
    "gradient": {"color": _BASE_COLOR, "color2": _SECOND_COLOR, "direction": 0.0},
    "ripple": {"color": _BASE_COLOR, "color2": _DARK, "speed": 0.7, "width": 0.5},
    "sparkle": {"color": "#FFFFFF", "color2": _DARK, "speed": 8.0, "density": 0.18},
}
_VIDEO_DEFAULTS = {
    "fit": "contain",
    "scale": 1.0,
    "rotation": 0.0,
    "brightness": 1.0,
    "contrast": 1.0,
    "crop_left": 0.0,
    "crop_top": 0.0,
    "crop_right": 1.0,
    "crop_bottom": 1.0,
}
PIXEL_FILL_BASES = {
    "wiring": "按接线地址", "rows": "按画布行", "columns": "按画布列", "axis": "沿指定角度", "radial": "按离中心距离",
}
PIXEL_FILL_ORDERS = {"forward": "正向", "reverse": "反向", "outside_in": "从两端向中间", "inside_out": "从中间向两端"}
_FILL_DIRECTIONS = {
    "wiring": ("从首灯到末灯", "从末灯到首灯"),
    "rows": ("从上到下", "从下到上"),
    "columns": ("从左到右", "从右到左"),
    "radial": ("从中心向外", "从外向中心"),
}


def fill_order_label(basis: str, order: str) -> str:
    if order in ("forward", "reverse") and basis in _FILL_DIRECTIONS:
        return _FILL_DIRECTIONS[basis][int(order == "reverse")]
    return PIXEL_FILL_ORDERS[order]


def _unit_number(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def valid_pixel_fill(value: object) -> bool:
    if not isinstance(value, dict) or value.keys() - {"duration_ms", "order", "basis", "angle", "steps", "keyframes"}:
        return False
    duration, order = value.get("duration_ms"), value.get("order")
    basis = value.get("basis", "wiring")
    if (type(duration) is not int or not 1 <= duration <= MAX_DURATION_MS
            or not isinstance(order, str) or order not in PIXEL_FILL_ORDERS
            or not isinstance(basis, str) or basis not in PIXEL_FILL_BASES):
        return False
    if "steps" in value and (type(value["steps"]) is not int or not 1 <= value["steps"] <= 1024):
        return False
    angle = value.get("angle", 0)
    if ("angle" in value and basis != "axis") or type(angle) not in (int, float) or not -360 <= angle <= 360:
        return False
    if "keyframes" not in value:
        return True
    keys = value["keyframes"]
    return (isinstance(keys, list) and 2 <= len(keys) <= 16
            and all(isinstance(k, list) and len(k) == 2 and all(map(_unit_number, k)) for k in keys)
            and keys[0] == [0, 0] and keys[-1] == [1, 1]
            and all(a[0] < b[0] and a[1] <= b[1] for a, b in zip(keys, keys[1:])))


def effect_defaults(key: str) -> dict:
    return _EFFECT_DEFAULTS[key].copy()


def video_defaults() -> dict:
    return _VIDEO_DEFAULTS.copy()


class VideoFrames(Protocol):
    def get_frame(self, asset_id: str, time_ms: float) -> np.ndarray: ...


@dataclass(frozen=True)
class _Region:
    indices: slice | np.ndarray
    xy: np.ndarray
    size: np.ndarray
    seeds: np.ndarray

    @cached_property
    def effect_inputs(self):
        x, y = (self.xy / np.where(self.size > 1e-9, self.size, 1) + 0.5).T
        count = len(self.xy)
        return x, y, np.arange(count) / max(1, count - 1), self.seeds / 2**32


class CompiledLayout:
    def __init__(self, layout: Layout):
        self._xy = np.array([(point.x_mm, point.y_mm) for point in layout.points], dtype=np.float64).reshape(-1, 2)
        self._seeds = np.array([
            int.from_bytes(blake2s(point.id.encode("utf-8"), digest_size=4).digest(), "little")
            for point in layout.points
        ], dtype=np.uint32)
        by_group: dict[str, list[int]] = {}
        for index, point in enumerate(layout.points):
            by_group.setdefault(point.group, []).append(index)
        self._groups = {name: np.asarray(indices, dtype=np.intp) for name, indices in by_group.items()}
        self._regions = {(): self._region(slice(None))}
        self._points = tuple(layout.points)
        self._addresses = None
        self._fill_ranks: dict[tuple, tuple[np.ndarray, int] | None] = {}
        self._procedural = {}

    @property
    def count(self) -> int:
        return len(self._xy)

    def _region(self, indices: slice | np.ndarray) -> _Region:
        xy = self._xy[indices]
        center = size = np.zeros(2)
        if len(xy):
            low, high = xy.min(axis=0), xy.max(axis=0)
            center = (low + high) * 0.5
            size = high - low
        return _Region(indices, xy - center, size, self._seeds[indices])

    def region(self, groups: list[str] | tuple[str, ...]) -> _Region:
        key = tuple(sorted(set(groups)))
        if key not in self._regions:
            matches = [self._groups[group] for group in key if group in self._groups]
            indices = np.sort(np.concatenate(matches)) if matches else np.empty(0, dtype=np.intp)
            self._regions[key] = self._region(indices)
        return self._regions[key]

    def custom_effect(self, params):
        key = id(params)
        if key not in self._procedural:
            program = validate_parameters(params)
            if len(self._procedural) >= 32:
                self._procedural.pop(next(iter(self._procedural)))
            self._procedural[key] = params, program, parameter_values(program.parameters, params.get("values", {}))
        _, program, values = self._procedural[key]
        return program, values

    def _wire_ranks(self, region: _Region) -> np.ndarray | None:
        if self._addresses is None:
            addresses = tuple(map(pixel_address, self._points))
            counts = Counter(addresses)
            self._addresses = tuple(address if counts[address] == 1 else None for address in addresses)
        addresses = (self._addresses if isinstance(region.indices, slice)
                     else tuple(self._addresses[i] for i in region.indices))
        if None in addresses:
            return None
        ordered = sorted(range(len(addresses)), key=lambda i: pixel_address_sort_key(addresses[i]))
        ranks = np.empty(len(ordered), dtype=np.intp)
        ranks[ordered] = np.arange(len(ordered))
        return ranks

    def fill_ranks(self, groups: list[str], region: _Region, fill: dict) -> tuple[np.ndarray, int] | None:
        basis, angle = fill.get("basis", "wiring"), fill.get("angle", 0) % 360
        order, steps = fill["order"], fill.get("steps")
        key = tuple(sorted(set(groups))), basis, angle, order, steps
        if key in self._fill_ranks:
            return self._fill_ranks[key]
        if basis == "wiring":
            ranks = self._wire_ranks(region)
            if ranks is None:
                self._fill_ranks[key] = None
                return None
            levels = len(ranks)
        else:
            x, y = region.xy.T
            if basis == "rows":
                values = y
            elif basis == "columns":
                values = x
            elif basis == "radial":
                values = np.hypot(x, y)
            else:
                direction = math.radians(angle)
                values = x * math.cos(direction) + y * math.sin(direction)
            unique, ranks = np.unique(np.round(values, 8), return_inverse=True)
            levels = len(unique)
        if steps is not None and steps < levels:
            ranks = ranks * steps // levels
            levels = steps
        last = levels - 1
        if order == "reverse":
            ranks = last - ranks
        elif order in ("outside_in", "inside_out"):
            ranks = np.minimum(ranks, last - ranks)
            last //= 2
            if order == "inside_out":
                ranks = last - ranks
        self._fill_ranks[key] = ranks, last
        return ranks, last


def compile_layout(layout: Layout) -> CompiledLayout:
    return CompiledLayout(layout)


def _color(value: str) -> np.ndarray:
    try:
        if not isinstance(value, str) or not value.startswith("#") or len(value) != 7:
            raise ValueError
        values = bytes.fromhex(value[1:])
    except ValueError as error:
        raise ValueError(f"颜色需使用 #RRGGBB 格式：{value!r}") from error
    return np.frombuffer(values, dtype=np.uint8).astype(np.float32)


def _number(params: dict, name: str, minimum: float, maximum: float) -> float:
    number = float(params[name])
    if not math.isfinite(number):
        raise ValueError(f"灯效参数必须为有限数值：{name}")
    return min(maximum, max(minimum, number))


def _axis(region: _Region, degrees: float) -> np.ndarray:
    angle = math.radians(degrees)
    distance = region.xy[:, 0] * math.cos(angle) + region.xy[:, 1] * math.sin(angle)
    low, high = distance.min(), distance.max()
    return (distance - low) / (high - low) if high - low > 1e-9 else np.full(len(distance), 0.5)


def _sparkle(region: _Region, tick: int, seed: str) -> np.ndarray:
    salt = int.from_bytes(blake2s(seed.encode("utf-8"), digest_size=4).digest(), "little")
    values = region.seeds ^ np.uint32((salt + tick * 0x9E3779B9) & 0xFFFFFFFF)
    values ^= values >> np.uint32(16)
    values *= np.uint32(0x7FEB352D)
    values ^= values >> np.uint32(15)
    values *= np.uint32(0x846CA68B)
    values ^= values >> np.uint32(16)
    return values.astype(np.float64) / 2**32


def _render_effect(clip: Clip, region: _Region, elapsed: float) -> np.ndarray:
    key = clip.source
    if key not in _EFFECT_DEFAULTS:
        raise ValueError(f"未知灯效：{key}")
    params = _EFFECT_DEFAULTS[key] | clip.params
    if key == "solid":
        return _color(params["color"])

    cycles = elapsed * _number(params, "speed", 0, 100) if "speed" in params else 0
    if key == "rainbow":
        phase = (_axis(region, _number(params, "direction", -36000, 36000)) - cycles) % 1
        hue = (phase[:, None] * 6 + np.array([5, 3, 1])) % 6
        return (1 - np.clip(np.minimum(hue, 4 - hue), 0, 1)) * 255

    color, background = _color(params["color"]), _color(params["color2"])
    if key == "breath":
        amount = 0.5 - 0.5 * math.cos(math.tau * (cycles % 1))
        return background + (color - background) * amount
    if key == "blink":
        return color if cycles % 1 < _number(params, "width", 0, 1) else background

    if key == "sparkle":
        amount = _sparkle(region, math.floor(cycles), clip.id) < _number(params, "density", 0, 1)
    elif key == "ripple":
        radius = np.hypot(region.xy[:, 0], region.xy[:, 1])
        max_radius = max(1e-9, radius.max())
        distance = np.abs((radius * 2 / max_radius - cycles + 0.5) % 1 - 0.5) * 2
        width = _number(params, "width", 1e-6, 1)
        amount = np.maximum(0, 1 - distance / width)
    else:
        axis = _axis(region, _number(params, "direction", -36000, 36000))
        if key == "gradient":
            amount = 1 - axis
        elif key == "flow":
            width = _number(params, "width", 1e-6, 1)
            distance = np.abs((axis - cycles + 0.5) % 1 - 0.5) * 2
            amount = np.maximum(0, 1 - distance / width)
        else:
            width = _number(params, "width", 0, 1)
            amount = (axis * 3 - cycles) % 1 < width
    return background + (color - background) * amount[:, None]


def _render_video(
    clip: Clip, region: _Region, elapsed_ms: float, video: VideoFrames,
) -> tuple[np.ndarray, np.ndarray]:
    params = _VIDEO_DEFAULTS | clip.params
    frame = video.get_frame(clip.source, clip.source_in_ms + elapsed_ms)
    height, width = frame.shape[:2]
    left = _number(params, "crop_left", 0, 1)
    right = _number(params, "crop_right", 0, 1)
    top = _number(params, "crop_top", 0, 1)
    bottom = _number(params, "crop_bottom", 0, 1)
    if left >= right or top >= bottom:
        raise ValueError("视频裁剪区域的宽高必须大于零")

    cropped_width, cropped_height = width * (right - left), height * (bottom - top)
    angle = math.radians(_number(params, "rotation", -36000, 36000))
    sine, cosine = math.sin(angle), math.cos(angle)
    rotated_width = abs(cosine) * cropped_width + abs(sine) * cropped_height
    rotated_height = abs(sine) * cropped_width + abs(cosine) * cropped_height
    stage_width, stage_height = region.size
    if stage_width == 0 and stage_height == 0:
        stage_width, stage_height = rotated_width, rotated_height
    elif stage_height == 0:
        stage_height = stage_width * rotated_height / rotated_width
    elif stage_width == 0:
        stage_width = stage_height * rotated_width / rotated_height

    sx, sy = stage_width / rotated_width, stage_height / rotated_height
    fit = params["fit"]
    if fit == "contain":
        sx = sy = min(sx, sy)
    elif fit == "cover":
        sx = sy = max(sx, sy)
    elif fit != "stretch":
        raise ValueError(f"未知视频适配方式：{fit}")
    zoom = _number(params, "scale", 0.01, 100)
    x, y = region.xy[:, 0] / (sx * zoom), region.xy[:, 1] / (sy * zoom)
    u = (cosine * x + sine * y) / cropped_width + 0.5
    v = (-sine * x + cosine * y) / cropped_height + 0.5
    epsilon = 1e-8
    visible = (u >= -epsilon) & (u <= 1 + epsilon) & (v >= -epsilon) & (v <= 1 + epsilon)
    px = (left + np.clip(u, 0, 1) * (right - left)) * (width - 1)
    py = (top + np.clip(v, 0, 1) * (bottom - top)) * (height - 1)
    x0, y0 = px.astype(np.intp), py.astype(np.intp)
    x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
    fx, fy = (px - x0)[:, None], (py - y0)[:, None]
    upper = frame[y0, x0] * (1 - fx) + frame[y0, x1] * fx
    lower = frame[y1, x0] * (1 - fx) + frame[y1, x1] * fx
    sampled = upper * (1 - fy) + lower * fy
    contrast = _number(params, "contrast", 0, 4)
    brightness = _number(params, "brightness", 0, 4)
    corrected = ((sampled - 127.5) * contrast + 127.5) * brightness
    return np.clip(corrected, 0, 255), visible[:, None]


def render_frame(
    program: Program,
    index: int,
    compiled: CompiledLayout,
    video: VideoFrames | None = None,
) -> np.ndarray:
    if not 0 <= index < program.frame_count:
        raise IndexError(f"帧序号超出节目范围：{index}")
    tick = index * 1000
    time_ms = tick / program.fps
    result = np.zeros((compiled.count, 3), dtype=np.float32)
    active = []
    for clip in program.clips:
        end_ms = clip.end_in(program.duration_ms)
        if clip.start_ms * program.fps <= tick < end_ms * program.fps:
            active.append((clip, end_ms))
    prepare_video = getattr(video, "prepare_frame", None)
    if prepare_video is not None:
        prepare_video(clip.source for clip, _ in active if clip.kind == "video" and clip.opacity > 0)
    for clip, end_ms in sorted(active, key=lambda item: item[0].track):
        region = compiled.region(clip.target_groups)
        if not len(region.xy):
            continue
        elapsed_ms = time_ms - clip.start_ms
        alpha = clip.opacity
        fade_in = min(1, elapsed_ms / clip.fade_in_ms) if clip.fade_in_ms else 1
        fade_out = min(1, (end_ms - time_ms) / clip.fade_out_ms) if clip.fade_out_ms else 1
        if clip.params.get("fade_curve") == "smooth":
            fade_in = fade_in * fade_in * (3 - 2 * fade_in)
            fade_out = fade_out * fade_out * (3 - 2 * fade_out)
        alpha *= fade_in
        alpha *= fade_out
        if alpha <= 0:
            continue
        if clip.kind == "effect":
            fill = clip.params.get("pixel_fill")
            if valid_pixel_fill(fill):
                sequence = compiled.fill_ranks(clip.target_groups, region, fill)
                if sequence is None:
                    continue
                first = first_frame_at_or_after(clip.start_ms, program.fps)
                last = min(first_frame_at_or_after(clip.start_ms + fill["duration_ms"], program.fps),
                           first_frame_at_or_after(end_ms, program.fps) - 1)
                if index < last:
                    ranks, end_rank = sequence
                    if "keyframes" in fill:
                        times, positions = zip(*fill["keyframes"])
                        progress = np.interp((index - first) / (last - first), times, positions)
                        cutoff = int(progress * end_rank)
                    else:
                        cutoff = (index - first) * end_rank // (last - first)
                    alpha = alpha * (ranks[:, None] <= cutoff)
            if clip.source == PROCEDURAL:
                effect, knobs = compiled.custom_effect(clip.params)
                wiring = 0
                if effect.uses_wiring:
                    sequence = compiled.fill_ranks(clip.target_groups, region, {"basis": "wiring", "order": "forward"})
                    if sequence is None:
                        raise ValueError(f"「{clip.name}」需要完整且唯一的接线地址。")
                    ranks, highest = sequence
                    wiring = ranks / max(1, highest)
                first = first_frame_at_or_after(clip.start_ms, program.fps)
                last = first_frame_at_or_after(end_ms, program.fps) - 1
                progress = (index - first) / max(1, last - first)
                x, y, order, seed = region.effect_inputs
                sampled, mask = effect.render(knobs, x, y, wiring, order, elapsed_ms / 1000, progress, seed)
                alpha = alpha * mask
            else:
                sampled = _render_effect(clip, region, elapsed_ms / 1000)
        elif clip.kind == "video":
            if video is None:
                continue
            sampled, visible = _render_video(clip, region, elapsed_ms, video)
            alpha = alpha * visible
        else:
            raise ValueError(f"未知片段类型：{clip.kind}")
        under = result[region.indices]
        if clip.blend == "add":
            result[region.indices] = np.minimum(under + sampled * alpha, 255)
        else:
            result[region.indices] = under + (sampled - under) * alpha
    return (result + 0.5).astype(np.uint8)
