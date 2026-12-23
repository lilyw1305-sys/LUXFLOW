"""Local geometry selectors and staged layout editing for the assistant."""

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace
import re

from .hardware import (first_available_address, group_label, hardware_address, port_points, renumber_route,
                       valid_player_number, validate_players)
from .layout import (MAX_GENERATED_POINTS, delete_layout_points, generate_grid, generate_grid_strip, generate_polygon,
                     move_grid_points, rotate_grid_points, snap_to_grid, strip_grid_sites, validate_grid_points)
from .models import MAX_PORT_PIXELS, PORT_COUNT, Layout, PlayerConfig, Point, Program


_REF = re.compile(r"l[1-9][0-9]{0,2}(?:_[1-9][0-9]{0,2})?\Z")
_AXES = {"rows": "y_mm", "columns": "x_mm"}
MAX_PARTS = 64
_CREATION = {"add_grid", "add_points", "add_path"}
_GEOMETRY_FIELDS = {"move": {"delta_mm", "to_mm"}, "set_position": {"xy_mm"}, "rotate": {"degrees"},
                    "align": set(), "delete_points": set(), "clear_wiring": set()}
_PLAYER_COMMANDS = {"add_player", "set_player", "set_port", "remove_player"}


def _xy(value):
    if (not isinstance(value, list) or len(value) != 2
            or any(type(v) not in (int, float) or not -1e9 <= v <= 1e9 for v in value)):
        raise ValueError("坐标或位移须为有效的 [X,Y] 毫米数值。")
    return tuple(value)


def fixture_refs(layout: Layout) -> dict:
    return {f"h{i}": fixture for i, fixture in enumerate(layout.fixtures, 1)}


def _indices(value, count):
    if not isinstance(value, list) or not value or any(type(i) is not int or not 1 <= i <= count for i in value):
        raise ValueError(f"行列索引须在 1 到 {count} 之间。")
    return {i - 1 for i in value}


def select_points(layout: Layout, groups: dict[str, str], selector: dict, *, selection=frozenset(), generated=None,
                  players=None) -> list[Point]:
    if (not isinstance(selector, dict) or not selector
            or selector.keys() - {"all", "selected", "groups", "fixtures", "rows", "columns", "x", "y", "box_mm",
                                  "indices", "addresses"}):
        raise ValueError("请选择有效的布灯选区，可按选中灯珠、分组、灯具、坐标、序号或物理地址筛选。")
    if "all" in selector and selector["all"] is not True:
        raise ValueError("all 只能为 true。")
    points = layout.points
    if "selected" in selector:
        if selector["selected"] is not True:
            raise ValueError("selected 只能为 true。")
        points = [p for p in points if p.id in selection]
    fixtures = {ref: fixture.id for ref, fixture in fixture_refs(layout).items()} | (generated or {})
    for key, available, attribute in (("groups", groups, "group"), ("fixtures", fixtures, "fixture_id")):
        if key not in selector:
            continue
        refs = selector[key]
        if (not isinstance(refs, list) or not refs
                or any(not isinstance(ref, str) or ref not in available for ref in refs)):
            raise ValueError(f"{key} 引用了未知的工程对象。")
        values = {available[ref] for ref in refs}
        points = [p for p in points if getattr(p, attribute) in values]
    if "addresses" in selector:
        address = selector["addresses"]
        if not isinstance(address, dict) or address.keys() != {"player", "port", "indices"}:
            raise ValueError("addresses 需要 player、port 和 indices。")
        ref, port = address["player"], address["port"]
        available = player_refs(layout) if players is None else players
        if not isinstance(ref, str) or ref not in available or type(port) is not int or not 1 <= port <= PORT_COUNT:
            raise ValueError("物理地址须指定有效的播放器和端口。")
        key = available[ref].number.casefold(), port
        indices = _indices(address["indices"], MAX_PORT_PIXELS)
        points = [p for p in points if hardware_address(p) == key and p.index - 1 in indices]
    if not points:
        return []
    # Resolve rows and columns against the same input so combined filters are order independent.
    positions = {}
    for key, attr in _AXES.items():
        if key in selector:
            levels = sorted({round(getattr(p, attr), 8) for p in points})
            positions[attr] = {levels[i] for i in _indices(selector[key], len(levels))}
    for key in ("x", "y"):
        if key not in selector:
            continue
        bounds = selector[key]
        if (not isinstance(bounds, list) or len(bounds) != 2
                or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in bounds) or bounds[0] > bounds[1]):
            raise ValueError("x/y 的选区须为 0 到 1 的范围。")
        attr = f"{key}_mm"
        levels = {round(getattr(p, attr), 8) for p in points}
        start, end = min(levels), max(levels)
        positions[attr] = {v for v in positions.get(attr, levels)
                           if start == end and bounds[0] == 0
                           or start != end and bounds[0] <= (v - start) / (end - start) <= bounds[1]}
    if "box_mm" in selector:
        box = selector["box_mm"]
        if not isinstance(box, list) or len(box) != 2:
            raise ValueError("box_mm 须为 [[左,上],[右,下]]。")
        (left, top), (right, bottom) = map(_xy, box)
        if left > right or top > bottom:
            raise ValueError("请按左上、右下的顺序给出选区坐标。")
        points = [p for p in points if left <= p.x_mm <= right and top <= p.y_mm <= bottom]
    points = [p for p in points if all(round(getattr(p, attr), 8) in values for attr, values in positions.items())]
    if "indices" in selector:
        indices = _indices(selector["indices"], len(points))
        points = [p for i, p in enumerate(points) if i in indices]
    return points


def inspect_layout(layout: Layout, groups: dict[str, str], selector: dict, *, selection=frozenset(),
                   generated=None, bounds=False, players=None) -> dict:
    points = select_points(layout, groups, selector, selection=selection, generated=generated, players=players)
    counts = Counter(p.group for p in points)
    matched = [(ref, counts[name]) for ref, name in groups.items() if counts[name]]
    data = {"pixels": len(points), "group_count": len(counts), "groups": dict(matched[:MAX_PARTS])}
    for key, attr in _AXES.items():
        sizes = Counter(round(getattr(p, attr), 8) for p in points)
        data[key] = len(sizes)
        if len(sizes) <= MAX_PARTS:
            data[f"{key}_sizes"] = [sizes[p] for p in sorted(sizes)]
    if bounds and points:
        data["bounds_mm"] = [[min(p.x_mm for p in points), min(p.y_mm for p in points)],
                             [max(p.x_mm for p in points), max(p.y_mm for p in points)]]
        data["grid_mm"] = layout.grid_mm
    return data


def _name(value):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > 80
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise ValueError("灯位组名须为 1–80 个有效字符。")
    return value.strip()


def player_refs(layout: Layout) -> dict:
    return {f"d{i}": player for i, player in enumerate(layout.players, 1)}


def port_summary(layout: Layout, players=None) -> dict:
    routes = port_points(layout)
    return {ref: {"name": player.name, "number": player.number,
                  "confirmed": player.confirmed,
                  "ports": [[p.pixel_count, len(routes[player.number.casefold(), channel])]
                            for channel, p in enumerate(player.ports, 1)],
                  "settings": [[p.pixel_type, p.color_order, p.extract_white] for p in player.ports]}
            for ref, player in (player_refs(layout) if players is None else players).items()}


def _grid(operation, layout):
    if (not {"op", "ref", "name", "rows", "columns"} <= operation.keys()
            or operation.keys() - {"op", "ref", "name", "rows", "columns", "kind", "origin_mm", "spacing_cells",
                                   "start", "direction", "serpentine"}):
        raise ValueError("add_grid 须指定 ref、name、rows 和 columns。")
    rows, columns = operation["rows"], operation["columns"]
    if type(rows) is not int or type(columns) is not int or min(rows, columns) < 1:
        raise ValueError("矩阵的行数和列数须为正整数。")
    name = _name(operation["name"])
    if any(point.group == name for point in layout.points) or any(fixture.name == name for fixture in layout.fixtures):
        raise ValueError("矩阵名称已存在，请用新名称。")
    spacing = operation.get("spacing_cells", [1, 1])
    if (not isinstance(spacing, list) or len(spacing) != 2
            or any(type(value) is not int or not 1 <= value <= 10000 for value in spacing)):
        raise ValueError("spacing_cells 须为列和行的网格间隔，各为 1–10000 格。")
    step = layout.grid_mm
    if "origin_mm" in operation:
        origin = operation["origin_mm"]
        if (not isinstance(origin, list) or len(origin) != 2
                or any(type(value) not in (float, int) or not -1e9 <= value <= 1e9 for value in origin)):
            raise ValueError("origin_mm 须为有效的左上角 [X,Y] 毫米坐标。")
    elif layout.points:
        origin = max(p.x_mm for p in layout.points) + 2 * step, min(p.y_mm for p in layout.points)
    else:
        origin = 0, 0
    start = operation.get("start", "top_left")
    direction = operation.get("direction", "rows")
    snake = operation.get("serpentine", True)
    kind = operation.get("kind", "screen")
    if (kind not in ("screen", "block") or start not in ("top_left", "top_right", "bottom_left", "bottom_right")
            or direction not in ("rows", "columns") or type(snake) is not bool):
        raise ValueError("请检查矩阵的走线起点、按行或按列方向及蛇形设置。")
    fixture, points = generate_grid(rows, columns, spacing[0] * step, spacing[1] * step,
                                    origin=snap_to_grid(*origin, step), name=name, kind=kind,
                                    start=start, direction=direction, serpentine=snake)
    validate_grid_points(points, layout.points, step)
    return fixture, points


def _draw(operation, layout):
    op, step = operation["op"], layout.grid_mm
    if op == "add_points":
        if operation.keys() != {"op", "ref", "name", "positions_mm"}:
            raise ValueError("add_points 须指定 ref、name 和 positions_mm。")
        positions = operation["positions_mm"]
        if not isinstance(positions, list) or not 1 <= len(positions) <= MAX_GENERATED_POINTS:
            raise ValueError("positions_mm 须包含灯珠坐标。")
        name = _name(operation["name"])
        points = [Point(x_mm=x, y_mm=y, group=name) for x, y in
                  (snap_to_grid(*_xy(position), step) for position in positions)]
        validate_grid_points(points, layout.points, step)
        return None, points
    if (not {"op", "ref", "name", "kind", "vertices_mm"} <= operation.keys()
            or operation.keys() - {"op", "ref", "name", "kind", "vertices_mm", "count", "spacing_mm"}):
        raise ValueError("add_path 须指定 ref、name、kind 和 vertices_mm。")
    kind, raw = operation["kind"], operation["vertices_mm"]
    if kind not in ("strip", "polygon") or not isinstance(raw, list) or not 2 <= len(raw) <= 256:
        raise ValueError("路径须为 strip 或 polygon，由 2–256 个网格顶点组成。")
    vertices = [snap_to_grid(*_xy(point), step) for point in raw]
    name = _name(operation["name"])
    if any(fixture.name == name for fixture in layout.fixtures):
        raise ValueError("灯具名称已存在，请用新名称。")
    if kind == "strip":
        count, spacing = operation.get("count"), operation.get("spacing_mm")
        if count is not None and (type(count) is not int or not 1 <= count <= MAX_GENERATED_POINTS):
            raise ValueError("灯带灯珠数必须为正整数。")
        if spacing is not None and (type(spacing) not in (int, float) or not 0 < spacing <= 1e9):
            raise ValueError("灯珠间距必须是正数。")
        sites = strip_grid_sites(vertices, step)
        if count is None and spacing is None:
            count = len(sites)
        fixture, points = generate_grid_strip(vertices, sites, step, count=count, spacing=spacing, name=name)
    else:
        if "count" in operation:
            raise ValueError("异形区域按间距铺灯。")
        spacing = operation.get("spacing_mm", step)
        if type(spacing) not in (int, float) or not 0 < spacing <= 1e9:
            raise ValueError("灯珠间距必须是正数。")
        pitch = max(1, round(spacing / step)) * step
        fixture, points = generate_polygon(vertices, pitch, pitch, name=name)
    validate_grid_points(points, layout.points, step)
    return fixture, points


def _geometry(operation, layout, points):
    op = operation["op"]
    options = operation.keys() - {"op", "selector"}
    required = _GEOMETRY_FIELDS[op]
    if options - required or (len(options) != 1 if op == "move" else options != required):
        raise ValueError(f"请检查 {op} 的字段，可用 {', '.join(sorted(required)) or 'selector'}。")
    count = f"{len(points):,} 颗灯珠"
    if op == "delete_points":
        delete_layout_points(layout, {p.id for p in points})
        return f"删除 · {count}"
    if op == "clear_wiring":
        addressed = [p for p in points if p.controller or p.port or p.index]
        for p in addressed:
            p.controller, p.port, p.index = "", "", 0
        return f"清除配址 · {len(addressed):,} 颗灯珠" if addressed else ""
    if op == "rotate":
        degrees = operation["degrees"]
        if type(degrees) is not int or degrees not in (-270, -180, -90, 90, 180, 270):
            raise ValueError("布灯旋转使用 90° 的倍数，顺时针为正。")
        return f"旋转 · {degrees:g}° · {count}" if rotate_grid_points(layout, points, degrees // 90) else ""
    if op == "align":
        return f"对齐网格 · {count}" if move_grid_points(layout, points, (0, 0)) else ""
    if op == "set_position" and len(points) != 1:
        raise ValueError("改一颗灯珠的坐标时须选中单颗灯珠；整组选区请用 move。")
    if "delta_mm" in operation:
        offset = snap_to_grid(*_xy(operation["delta_mm"]), layout.grid_mm)
    else:
        x, y = snap_to_grid(*_xy(operation.get("to_mm", operation.get("xy_mm"))), layout.grid_mm)
        offset = x - min(p.x_mm for p in points), y - min(p.y_mm for p in points)
    if move_grid_points(layout, points, offset, move_outline=op == "move"):
        return f"移动 · {count} · ΔX {offset[0]:g} mm，ΔY {offset[1]:g} mm"
    return ""


def _wire(operation, layout, points, players):
    if (not {"op", "selector", "player", "port"} <= operation.keys()
            or operation.keys() - {"op", "selector", "player", "port", "start"}):
        raise ValueError("wire 须指定 selector、player 和 port，可选 start。")
    ref, port = operation["player"], operation["port"]
    player = players.get(ref) if isinstance(ref, str) else None
    if player is None or type(port) is not int or not 1 <= port <= PORT_COUNT:
        raise ValueError("配址须引用已配置播放器的 d 编号和 1–4 号端口。")
    capacity = min(MAX_PORT_PIXELS, player.ports[port - 1].pixel_count)
    key = player.number.casefold(), port
    chosen = {point.id for point in points}
    route = port_points(layout)[key]
    occupied = {point.index for point in route if point.id not in chosen}
    start = operation.get("start", 1)
    if type(start) is not int or not 1 <= start <= MAX_PORT_PIXELS:
        raise ValueError("起始地址须为 1–512 的整数。")
    if "start" not in operation:
        start = first_available_address(occupied, len(points))
    end = start + len(points) - 1
    if end > capacity or any(start <= index <= end for index in occupied):
        raise ValueError(f"{player.name} DATA{port} 容量为 {capacity} 颗，无法容纳这批连续地址或与现有接线重叠。")
    if all(hardware_address(point) == key and point.index > 0 for point in points):
        points = sorted(points, key=lambda point: point.index)
    changed = False
    for index, point in enumerate(points, start):
        changed |= hardware_address(point) != key or point.index != index
        point.controller, point.port, point.index = player.number, str(port), index
    return f"配址 · {player.name} DATA{port} · {start}–{end} · {len(points):,} 颗" if changed else ""


def _renumber(operation, layout, points):
    if operation.keys() - {"op", "selector", "reverse"} or type(operation.get("reverse", False)) is not bool:
        raise ValueError("renumber 需要 selector，可选布尔值 reverse。")
    targets = {hardware_address(p) for p in points}
    capacities = {(p.number.casefold(), i): config.pixel_count for p in layout.players
                  for i, config in enumerate(p.ports, 1)}
    targets.intersection_update(capacities)
    if not targets:
        raise ValueError("未找到选区所属的已配置端口。")
    routes = defaultdict(list)
    for point in layout.points:
        key = hardware_address(point)
        if key in targets:
            routes[key].append(point)
    reverse = operation.get("reverse", False)
    changes = []
    for key, route in routes.items():
        if len(route) > capacities[key]:
            raise ValueError(f"{key[0]} DATA{key[1]} 的灯数超过端口容量。")
        if renumber_route(route, reverse=reverse):
            if max(p.index for p in route) > capacities[key]:
                raise ValueError(f"{key[0]} DATA{key[1]} 有地址超过端口容量，请先重编。")
            changes.append(f"{'反向' if reverse else '重编'} · {key[0]} DATA{key[1]} · {len(route):,} 颗")
    return changes


def _player_edit(operation, layout, players):
    op = operation["op"]
    key = "ref" if op == "add_player" else "player"
    ref = operation.get(key)
    if not isinstance(ref, str) or not re.fullmatch(r"d[1-9][0-9]{0,5}", ref):
        raise ValueError("播放器须使用有效的 d 编号引用。")
    player = players.get(ref)
    if op == "add_player":
        if player is not None or operation.keys() != {"op", "ref", "number", "name"}:
            raise ValueError("add_player 需要未使用的 ref、number 和 name。")
        if not valid_player_number(operation["number"]):
            raise ValueError("播放器编号须为 1–32 个有效字符。")
        player = PlayerConfig(number=operation["number"], name=_name(operation["name"]))
        layout.players.append(player)
        validate_players(layout.players)
        players[ref] = player
        return f"新增播放器 · {player.number} · {player.name}"
    if player is None:
        raise ValueError("找不到所指定的播放器。")
    old = deepcopy(player)
    if op == "remove_player":
        if operation.keys() != {"op", "player"}:
            raise ValueError("remove_player 仅接受 player。")
        if any(p.controller.strip().casefold() == player.number.casefold() for p in layout.points):
            raise ValueError("该播放器仍有灯珠引用。请先重新配址或清除相关配址。")
        layout.players.remove(player)
        del players[ref]
        return f"移除播放器 · {old.name}"
    if op == "set_player":
        if operation.keys() - {"op", "player", "number", "name", "confirmed"}:
            raise ValueError("set_player 可修改 number、name 或 confirmed。")
        if "name" in operation:
            player.name = _name(operation["name"])
        player.number = operation.get("number", player.number)
        player.confirmed = operation.get("confirmed", player.confirmed)
        validate_players(layout.players)
        if player.number != old.number:
            for point in layout.points:
                if point.controller.strip().casefold() == old.number.casefold():
                    point.controller = player.number
        state = "已确认" if player.confirmed else "待确认"
        return f"修改播放器 · {player.number} · {player.name} · {state}" if player != old else ""
    port = operation.get("port")
    fields = {"pixel_count", "pixel_type", "color_order", "extract_white"}
    if type(port) is not int or not 1 <= port <= PORT_COUNT or operation.keys() - ({"op", "player", "port"} | fields):
        raise ValueError("set_port 需要有效的端口编号和端口设置。")
    config = player.ports[port - 1]
    for field in operation.keys() & fields:
        setattr(config, field, operation[field])
    if "pixel_type" in operation and "color_order" not in operation:
        if config.pixel_type not in ("RGB", "RGBW"):
            raise ValueError("灯珠类型须为 RGB 或 RGBW。")
        config.color_order = config.color_order.replace("W", "") + ("W" if config.pixel_type == "RGBW" else "")
    if type(config.extract_white) is not bool:
        raise ValueError("自动提白设置须为布尔值。")
    validate_players(layout.players)
    highest = max((p.index for p in port_points(layout)[player.number.casefold(), port]), default=0)
    if "pixel_count" in operation and config.pixel_count < highest:
        raise ValueError(f"端口仍使用地址 {highest}。先移走相关地址，再降低容量。")
    state = "自动提白" if config.pixel_type == "RGBW" and config.extract_white else ""
    return (f"端口设置 · {player.name} DATA{port} · {config.pixel_count} 颗 · {config.pixel_type} {config.color_order} {state}".rstrip()
            if config != old.ports[port - 1] else "")


@dataclass(frozen=True)
class LayoutDraft:
    layout: Layout
    groups: dict[str, str]
    remap: dict[str, tuple[str, ...]]
    changes: tuple[str, ...]
    generated_fixtures: dict[str, str]
    player_references: dict[str, PlayerConfig]

    def remap_program(self, program: Program) -> Program:
        clips = []
        for clip in program.clips:
            targets = list(dict.fromkeys(new for group in clip.target_groups for new in self.remap.get(group, (group,))))
            clips.append(replace(clip, target_groups=targets) if targets != clip.target_groups else clip)
        return replace(program, clips=clips)


def stage_layout(layout: Layout, groups: dict[str, str], operations, *, selection=frozenset()) -> LayoutDraft:
    if not isinstance(operations, list) or len(operations) > MAX_PARTS:
        raise ValueError(f"每批最多可有 {MAX_PARTS} 项布灯操作。")
    work = replace(layout, points=[replace(p) for p in layout.points], fixtures=deepcopy(layout.fixtures),
                   players=deepcopy(layout.players))
    refs = groups.copy()
    players = player_refs(work)
    generated = {}
    used = set()
    changes = []
    added_count = 0
    for operation in operations:
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
            raise ValueError("布灯操作缺少有效的 op。")
        op = operation["op"]
        if op in _PLAYER_COMMANDS:
            if change := _player_edit(operation, work, players):
                changes.append(change)
            continue
        if op in ("rename_layout", "set_grid"):
            key = "name" if op == "rename_layout" else "grid_mm"
            if operation.keys() != {"op", key}:
                raise ValueError(f"{op} 需要 {key}。")
            value = operation[key]
            if op == "rename_layout":
                value = _name(value)
            elif type(value) not in (int, float) or not 0.001 <= value <= 1_000_000:
                raise ValueError("网格间距须在 0.001–1000000 毫米之间。")
            if value != getattr(work, key):
                changes.append(f"布灯图名称 · {value}" if op == "rename_layout" else f"网格间距 · {value:g} mm")
                setattr(work, key, value)
            continue
        if op not in _CREATION and op not in _GEOMETRY_FIELDS and op not in ("assign", "partition", "wire", "renumber"):
            raise ValueError("未知的布灯操作。")
        ref = operation.get("ref")
        if op in _CREATION or op in ("assign", "partition"):
            if not isinstance(ref, str) or not _REF.fullmatch(ref) or "_" in ref or ref in refs or ref in used:
                raise ValueError("布灯操作须用未占用的新引用，例如 l1。")
            used.add(ref)
        if op in _CREATION:
            if op == "add_grid":
                fixture, points = _grid(operation, work)
            else:
                fixture, points = _draw(operation, work)
            added_count += len(points)
            if added_count > MAX_GENERATED_POINTS:
                raise ValueError(f"每批最多可生成 {MAX_GENERATED_POINTS:,} 颗灯珠。")
            work.points.extend(points)
            refs[ref] = points[0].group
            if fixture is not None:
                work.fixtures.append(fixture)
                generated[ref] = fixture.id
            shape = (f"矩阵 {operation['rows']} 行 × {operation['columns']} 列" if op == "add_grid"
                     else "灯带" if fixture is not None and fixture.kind == "strip" else "灯位")
            changes.append(f"新增{shape} · {refs[ref]} · {len(points):,} 颗")
            continue
        chosen = select_points(work, refs, operation.get("selector"), selection=selection, generated=generated,
                               players=players)
        if not chosen:
            raise ValueError("所选范围没有灯珠。可先查询实际灯位分布。")
        if op in _GEOMETRY_FIELDS:
            if change := _geometry(operation, work, chosen):
                changes.append(change)
        elif op == "renumber":
            changes.extend(_renumber(operation, work, chosen))
        elif op == "wire":
            if change := _wire(operation, work, chosen, players):
                changes.append(change)
        elif op == "assign":
            if operation.keys() != {"op", "selector", "ref", "name"}:
                raise ValueError("assign 只接受 selector、ref 和 name。")
            name = _name(operation["name"])
            refs[ref] = name
            for point in chosen:
                point.group = name
        else:
            if (operation.keys() - {"op", "selector", "ref", "by", "prefix", "steps", "reverse"}
                    or not {"by", "prefix"} <= operation.keys()):
                raise ValueError("partition 需要 by 和 prefix，可选 steps 或 reverse。")
            axis = operation["by"]
            if not isinstance(axis, str) or axis not in _AXES:
                raise ValueError("partition 的 by 须为 rows 或 columns。")
            reverse = operation.get("reverse", False)
            if type(reverse) is not bool:
                raise ValueError("reverse 须为布尔值。")
            attr = _AXES[axis]
            levels = sorted({round(getattr(p, attr), 8) for p in chosen}, reverse=reverse)
            steps = operation.get("steps", len(levels))
            if type(steps) is not int or not 1 <= steps <= min(MAX_PARTS, len(levels)):
                raise ValueError(f"分格数须在 1 到 {min(MAX_PARTS, len(levels))} 之间。")
            prefix = _name(operation["prefix"])
            names = [_name(f"{prefix}{i}") for i in range(1, steps + 1)]
            if set(names) & {p.group for p in work.points}:
                raise ValueError("分格会覆盖已有组名，请使用其他前缀。")
            if any(f"{ref}_{i}" in refs for i in range(1, steps + 1)):
                raise ValueError("分格引用已被使用。")
            by_position = {level: names[i * steps // len(levels)] for i, level in enumerate(levels)}
            refs.update({f"{ref}_{i}": name for i, name in enumerate(names, 1)})
            for point in chosen:
                point.group = by_position[round(getattr(point, attr), 8)]
    transitions = defaultdict(Counter)
    originals = {p.id: p.group for p in layout.points}
    for after in work.points:
        if after.id in originals:
            transitions[originals[after.id]][after.group] += 1
    changed = {source: counts for source, counts in transitions.items() if set(counts) != {source}}
    live = {p.group for p in work.points}
    if len(live - set(groups.values())) > MAX_PARTS:
        raise ValueError(f"每批最多可新建 {MAX_PARTS} 个灯位组。")
    refs = {ref: name for ref, name in refs.items() if name in live}
    added = defaultdict(Counter)
    new_fixtures = set(generated.values())
    for point in work.points:
        if point.fixture_id in new_fixtures:
            added[point.fixture_id][point.group] += 1
    for fixture in work.fixtures:
        if fixture.id in added and set(added[fixture.id]) != {fixture.name}:
            changes.append(f"分组 · {fixture.name} · " + "、".join(
                f"{group_label(name)} {count:,} 颗" for name, count in added[fixture.id].items()))
    changes.extend(f"布灯 · {group_label(source)} → " + "、".join(f"{group_label(name)} {count:,} 颗"
                                                                 for name, count in counts.items())
                   for source, counts in changed.items())
    return LayoutDraft(work, refs, {name: tuple(counts) for name, counts in changed.items()}, tuple(changes), generated, players)
