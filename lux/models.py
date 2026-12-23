from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4


MAX_TRACKS = 32
MAX_DURATION_MS = 43_200_000
PORT_COUNT = 4
MAX_PORT_PIXELS = 512
DEFAULT_LAYOUT_GRID_MM = 5.0


def new_id() -> str:
    return uuid4().hex


def frame_time_ms(index: int, fps: int) -> int:
    """Integer editing position for a frame sampled at index / fps seconds."""
    return index * 1000 // fps


def frame_at_time(ms: int, fps: int) -> int:
    """Last frame whose displayed integer position is at or before ms."""
    return ((ms + 1) * fps - 1) // 1000


def first_frame_at_or_after(ms: int, fps: int) -> int:
    """First exact sample within a clip starting at ms."""
    return (ms * fps + 999) // 1000


class CancelledError(RuntimeError):
    """A background job was cancelled at the user's request."""


@dataclass
class Point:
    id: str = field(default_factory=new_id)
    x_mm: float = 0.0
    y_mm: float = 0.0
    group: str = ""
    controller: str = ""
    port: str = ""
    index: int = 0
    fixture_id: str = ""


@dataclass
class Fixture:
    id: str = field(default_factory=new_id)
    name: str = "灯组"
    kind: str = "strip"
    vertices: list[list[float]] = field(default_factory=list)


@dataclass
class PortConfig:
    pixel_count: int = 0
    pixel_type: str = "RGB"
    color_order: str = "GRB"
    extract_white: bool = True


@dataclass(frozen=True)
class PlaybackPort:
    pixel_count: int
    color_order: str

    @property
    def byte_count(self) -> int:
        return self.pixel_count * len(self.color_order)


@dataclass
class PlayerConfig:
    number: str = "1"
    name: str = "播放器 1"
    ports: list[PortConfig] = field(default_factory=lambda: [PortConfig() for _ in range(PORT_COUNT)])
    confirmed: bool = True


@dataclass
class Layout:
    points: list[Point] = field(default_factory=list)
    fixtures: list[Fixture] = field(default_factory=list)
    name: str = "未命名布灯图"
    players: list[PlayerConfig] = field(default_factory=list)
    grid_mm: float = DEFAULT_LAYOUT_GRID_MM


@dataclass
class Clip:
    id: str = field(default_factory=new_id)
    name: str = "效果"
    kind: str = "effect"
    source: str = "solid"
    track: int = 0
    start_ms: int = 0
    duration_ms: int = 1_000
    source_in_ms: int = 0
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    target_groups: list[str] = field(default_factory=list)
    opacity: float = 1.0
    blend: str = "normal"
    params: dict = field(default_factory=dict)
    until_end: bool = False
    effect_group_id: str = ""

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms

    def end_in(self, program_duration_ms: int) -> int:
        return program_duration_ms if self.until_end else self.end_ms

    def duration_in(self, program_duration_ms: int) -> int:
        return self.end_in(program_duration_ms) - self.start_ms


@dataclass
class Program:
    id: str = field(default_factory=new_id)
    name: str = "节目 1"
    duration_ms: int = 10_000
    fps: int = 30
    clips: list[Clip] = field(default_factory=list)
    track_count: int = 3

    @property
    def frame_count(self) -> int:
        return (self.duration_ms * self.fps + 999) // 1_000


@dataclass
class Asset:
    id: str = field(default_factory=new_id)
    name: str = "视频"
    path: Path | None = None
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    embedded: bool = False


@dataclass
class Preset:
    id: str = field(default_factory=new_id)
    name: str = "自定义效果"
    effect: str = "solid"
    params: dict = field(default_factory=dict)


@dataclass
class Project:
    id: str = field(default_factory=new_id)
    name: str = "未命名工程"
    layout: Layout = field(default_factory=Layout)
    programs: list[Program] = field(default_factory=list)
    assets: list[Asset] = field(default_factory=list)
    presets: list[Preset] = field(default_factory=list)


def new_project() -> Project:
    return Project(programs=[Program()])


@dataclass
class WiringIssue:
    message: str
    point_ids: list[str] = field(default_factory=list)


def _port_groups(layout: Layout) -> dict[tuple[str, str], list[tuple[int, Point]]]:
    groups: dict[tuple[str, str], list[tuple[int, Point]]] = {}
    for position, point in enumerate(layout.points):
        key = point.controller.strip(), point.port.strip()
        groups.setdefault(key, []).append((position, point))
    return groups


def wiring_issues(layout: Layout, *, allow_gaps: bool = False) -> list[WiringIssue]:
    if not layout.points:
        return [WiringIssue("布灯图中没有灯位。")]

    unassigned = []
    issues = []
    for (controller, port), indexed in _port_groups(layout).items():
        by_number: dict[int, list[str]] = {}
        for _, point in indexed:
            if not controller or not port or type(point.index) is not int or point.index < 1:
                unassigned.append(point.id)
            else:
                by_number.setdefault(point.index, []).append(point.id)

        expected = 1
        for number, point_ids in sorted(by_number.items()):
            prefix = f"控制器 {controller} / 端口 {port}"
            if number > expected and not allow_gaps:
                missing = str(expected) if number == expected + 1 else f"{expected}–{number - 1}"
                issues.append(WiringIssue(f"{prefix} 缺少序号 {missing}。", point_ids))
            if len(point_ids) > 1:
                issues.append(WiringIssue(f"{prefix} 的序号 {number} 重复。", point_ids))
            expected = number + 1

    if unassigned:
        issues.insert(0, WiringIssue(f"有 {len(unassigned)} 个灯位尚未完整分配接线。", unassigned))
    return issues


def _label_key(label: str) -> tuple:
    if label.isascii() and label.isdecimal():
        digits = label.lstrip("0") or "0"
        return 0, len(digits), digits, label
    return 1, label.casefold(), label


def wire_indices(layout: Layout, *, allow_gaps: bool = False) -> list[int]:
    """Return layout positions in the deterministic order used on the wire."""
    issues = wiring_issues(layout, allow_gaps=allow_gaps)
    if issues:
        raise ValueError(issues[0].message)

    groups = _port_groups(layout)
    result = []
    for key in sorted(groups, key=lambda pair: (_label_key(pair[0]), _label_key(pair[1]))):
        result.extend(position for position, _ in sorted(groups[key], key=lambda entry: entry[1].index))
    return result
