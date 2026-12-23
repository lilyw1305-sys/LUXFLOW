"""LightNodeV2 configuration, address diagnostics and layout bindings."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from .models import MAX_PORT_PIXELS, PORT_COUNT, Clip, Layout, PlayerConfig, Point, Program, WiringIssue

_PLAYER_NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")


def valid_player_number(number: object) -> bool:
    return isinstance(number, str) and bool(_PLAYER_NUMBER.fullmatch(number))


def port_number(port: str) -> int | None:
    label = port.strip().upper().removeprefix("DATA")
    if label in ("1", "2", "3", "4"):
        return int(label)
    return None


def hardware_address(point: Point) -> tuple[str, int | None]:
    return point.controller.strip().casefold(), port_number(point.port)


def pixel_address(point: Point) -> tuple[str, int, int] | None:
    controller, port = hardware_address(point)
    if (not valid_player_number(controller) or port is None
            or type(point.index) is not int or not 1 <= point.index <= MAX_PORT_PIXELS):
        return None
    return controller, port, point.index


def pixel_address_sort_key(address: tuple[str, int, int]) -> tuple:
    controller, port, index = address
    numeric = controller.isascii() and controller.isdecimal()
    return (not numeric, int(controller) if numeric else controller, controller, port, index)


def pixel_group_status(layout: Layout) -> dict[str, tuple[int, bool]]:
    groups = defaultdict(list)
    addresses = Counter()
    for point in layout.points:
        address = pixel_address(point)
        groups[point.group].append(address)
        addresses[address] += 1
    return {group: (len(items), all(address is not None and addresses[address] == 1 for address in items))
            for group, items in groups.items()}


def can_fill_pixels(status: dict[str, tuple[int, bool]], groups: list[str]) -> bool:
    return bool(status) and all(status.get(group, (0, False))[1] for group in (groups or status))


def port_points(layout: Layout) -> dict[tuple[str, int | None], list[Point]]:
    routes = defaultdict(list)
    for point in layout.points:
        if point.index > 0:
            routes[hardware_address(point)].append(point)
    return routes


def first_available_address(occupied: Iterable[int], count: int) -> int:
    start = 1
    for address in sorted(occupied):
        if address >= start + count:
            break
        start = max(start, address + 1)
    return start


def renumber_route(points: list[Point], *, reverse: bool = False) -> bool:
    route = sorted(points, key=lambda p: p.index if p.index > 0 else float("inf"))
    addresses = [p.index for p in route]
    if not reverse or not all(i > 0 for i in addresses) or len(set(addresses)) != len(route):
        addresses = range(1, len(route) + 1)
    changed = False
    for address, point in zip(addresses, reversed(route) if reverse else route):
        changed |= point.index != address
        point.index = address
    return changed


def validate_players(players: list[PlayerConfig]) -> None:
    numbers = set()
    for player in players:
        if not valid_player_number(player.number):
            raise ValueError("设备编号须使用 1–32 个英文字母、数字、下划线或连字符，并以字母或数字开头。")
        key = player.number.casefold()
        if key in numbers:
            raise ValueError(f"设备编号 {player.number} 重复。")
        numbers.add(key)
        if not isinstance(player.name, str) or not player.name.strip() or type(player.confirmed) is not bool:
            raise ValueError(f"播放器 {player.number} 的名称或确认状态无效。")
        if len(player.ports) != PORT_COUNT:
            raise ValueError(f"播放器 {player.number} 须有四路输出。")
        for number, port in enumerate(player.ports, 1):
            if type(port.pixel_count) is not int or not 0 <= port.pixel_count <= MAX_PORT_PIXELS:
                raise ValueError(f"播放器 {player.number} 的 DATA{number} 灯数须为 0–512。")
            if (port.pixel_type not in ("RGB", "RGBW") or not isinstance(port.color_order, str)
                    or len(port.color_order) != len(port.pixel_type) or set(port.color_order) != set(port.pixel_type)
                    or type(port.extract_white) is not bool):
                raise ValueError(f"播放器 {player.number} 的 DATA{number} 类型、色序或白光设置无效。")


def suggest_legacy_players(layout: Layout) -> None:
    players = {}
    for point in layout.points:
        number = point.controller.strip()
        port = port_number(point.port)
        if not valid_player_number(number) or port is None or point.index < 1:
            continue
        key = number.casefold()
        if key not in players:
            players[key] = PlayerConfig(number=number, name=f"播放器 {number}", confirmed=False)
        config = players[key].ports[port - 1]
        config.pixel_count = max(config.pixel_count, min(point.index, MAX_PORT_PIXELS))
    layout.players = list(players.values())


def hardware_wiring_issues(layout: Layout, *, require_confirmed: bool = False) -> list[WiringIssue]:
    issues = []
    if not layout.points:
        issues.append(WiringIssue("布灯图中没有灯位。"))
    if require_confirmed and not layout.players:
        issues.append(WiringIssue("请在播放器设置页添加播放器并配置输出。"))
    players = {player.number.casefold(): player for player in layout.players}
    routes = defaultdict(list)
    unassigned = []
    for point in layout.points:
        if not point.controller.strip() or not point.port.strip() or type(point.index) is not int or point.index < 1:
            unassigned.append(point.id)
        else:
            routes[hardware_address(point)].append(point)
    if unassigned:
        issues.append(WiringIssue(f"有 {len(unassigned)} 个灯位尚未分配播放器、端口或物理地址。", unassigned))
    for (key, port), points in routes.items():
        ids = [point.id for point in points]
        player = players.get(key)
        if player is None:
            issues.append(WiringIssue(f"播放器 {points[0].controller} 未配置。", ids))
        elif port is None:
            issues.append(WiringIssue(f"播放器 {player.number} 有灯位使用无法识别的端口。请选择 DATA1–DATA4。", ids))
        else:
            config = player.ports[port - 1]
            prefix = f"播放器 {player.number} / DATA{port}"
            if not config.pixel_count:
                issues.append(WiringIssue(f"{prefix} 已停用。", ids))
                continue
            out_of_range = [p.id for p in points if p.index > config.pixel_count]
            if out_of_range:
                issues.append(WiringIssue(f"{prefix} 有灯位超出物理地址 1–{config.pixel_count}。", out_of_range))
            addresses = defaultdict(list)
            for point in points:
                addresses[point.index].append(point.id)
            for index, assigned in sorted(addresses.items()):
                if len(assigned) > 1:
                    issues.append(WiringIssue(f"{prefix} 的物理地址 {index} 重复。", assigned))
    if require_confirmed:
        for player in layout.players:
            if not player.confirmed:
                issues.append(WiringIssue(f"请在播放器设置页确认设备 {player.number} 的迁移配置。"))
    return issues


def group_label(group: str) -> str:
    return group or "未分组"


def missing_groups(layout: Layout, programs: Iterable[Program]) -> list[tuple[Program, Clip, tuple[str, ...]]]:
    available = {point.group for point in layout.points}
    result = []
    for program in programs:
        for clip in program.clips:
            missing = tuple(sorted(set(clip.target_groups) - available))
            if missing:
                result.append((program, clip, missing))
    return result
