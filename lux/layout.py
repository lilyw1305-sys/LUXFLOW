"""Geometry and CSV interchange for millimetre-based lighting layouts."""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

from .models import Fixture, Layout, Point


Position = tuple[float, float]
GridSite = tuple[int, int]
MAX_GENERATED_POINTS = 100_000
MAX_POLYGON_CANDIDATES = 2_000_000
CSV_FIELDS = ("x_mm", "y_mm", "group", "controller", "port", "index")


def _coordinate(value: float) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("灯位坐标必须是有限数值。")
    return result


def _positions(vertices: Iterable[Sequence[float]]) -> list[Position]:
    return [(_coordinate(x), _coordinate(y)) for x, y in vertices]


def _spacing(value: float) -> float:
    result = _coordinate(value)
    if result <= 0:
        raise ValueError("灯珠间距必须大于零。")
    return result


def grid_site(x: float, y: float, step: float) -> GridSite:
    return round(x / step), round(y / step)


def grid_position(site: GridSite, step: float) -> Position:
    return round(site[0] * step, 9), round(site[1] * step, 9)


def snap_to_grid(x: float, y: float, step: float) -> Position:
    return grid_position(grid_site(x, y, step), step)


def occupied_grid_sites(points: Iterable[Point], step: float) -> set[GridSite]:
    sites = set()
    for point in points:
        site = grid_site(point.x_mm, point.y_mm, step)
        x, y = grid_position(site, step)
        if abs(x - point.x_mm) <= 1e-8 and abs(y - point.y_mm) <= 1e-8:
            sites.add(site)
    return sites


def validate_grid_points(points: Iterable[Point], existing: Iterable[Point], step: float) -> None:
    occupied = occupied_grid_sites(existing, step)
    for point in points:
        site = grid_site(point.x_mm, point.y_mm, step)
        x, y = grid_position(site, step)
        if abs(x - point.x_mm) > 1e-8 or abs(y - point.y_mm) > 1e-8:
            raise ValueError(f"坐标 ({point.x_mm:g}, {point.y_mm:g}) 不在 {step:g} mm 网格交点上。")
        if site in occupied:
            raise ValueError(f"网格交点 ({x:g}, {y:g}) 已有灯珠。")
        occupied.add(site)


def grid_targets(positions: Iterable[Position], step: float, occupied: set[GridSite]) -> list[Position]:
    targets = []
    used = set()
    for x, y in positions:
        site = grid_site(x, y, step)
        target = grid_position(site, step)
        if site in used or site in occupied:
            raise ValueError(f"网格交点 ({target[0]:g}, {target[1]:g}) 已有灯珠或将有多颗灯珠重叠。")
        used.add(site)
        targets.append(target)
    return targets


def fully_selected_fixtures(layout: Layout, selected: set[str]) -> list[Fixture]:
    complete = {p.fixture_id for p in layout.points if p.id in selected and p.fixture_id}
    complete.difference_update(p.fixture_id for p in layout.points if p.id not in selected)
    return [fixture for fixture in layout.fixtures if fixture.id in complete]


def translate_fixtures(fixtures: Iterable[Fixture], offset: Position) -> None:
    dx, dy = offset
    for fixture in fixtures:
        fixture.vertices = [[round(x + dx, 9), round(y + dy, 9)] for x, y in fixture.vertices]


def move_grid_points(layout: Layout, points: list[Point], offset: Position, *, move_outline=False) -> bool:
    ids = {point.id for point in points}
    step = layout.grid_mm
    occupied = occupied_grid_sites((p for p in layout.points if p.id not in ids), step)
    dx, dy = offset
    targets = grid_targets(((p.x_mm + dx, p.y_mm + dy) for p in points), step, occupied)
    if all(target == (point.x_mm, point.y_mm) for point, target in zip(points, targets)):
        return False
    if move_outline:
        translate_fixtures(fully_selected_fixtures(layout, ids), offset)
    for point, (x, y) in zip(points, targets):
        point.x_mm, point.y_mm = x, y
    return True


def rotate_grid_points(layout: Layout, points: list[Point], quarter_turns: int = 1) -> bool:
    step = layout.grid_mm
    validate_grid_points(points, (), step)
    sites = [grid_site(p.x_mm, p.y_mm, step) for p in points]
    xs, ys = zip(*sites)
    center_x, center_y = min(xs) + max(xs), min(ys) + max(ys)
    quarter_turns %= 4
    # For a quarter turn, the pivot must have matching parity in doubled grid coordinates.
    if quarter_turns % 2 and (center_x - center_y) % 2:
        dx, dy = 2 * xs[0] - center_x, 2 * ys[0] - center_y
        if abs(dx) > abs(dy):
            center_x += 1 if dx > 0 else -1
        else:
            center_y += 1 if dy > 0 else -1
    center = center_x * step / 2, center_y * step / 2

    def turned(x, y):
        dx, dy = x - center[0], y - center[1]
        a, b = ((dx, dy), (-dy, dx), (-dx, -dy), (dy, -dx))[quarter_turns]
        return round(center[0] + a, 9), round(center[1] + b, 9)

    ids = {point.id for point in points}
    occupied = occupied_grid_sites((p for p in layout.points if p.id not in ids), step)
    targets = grid_targets((turned(*grid_position(site, step)) for site in sites), step, occupied)
    changed = targets != [(p.x_mm, p.y_mm) for p in points]
    for fixture in fully_selected_fixtures(layout, ids):
        vertices = [list(turned(x, y)) for x, y in fixture.vertices]
        if vertices != fixture.vertices:
            fixture.vertices = vertices
            changed = True
    for point, (x, y) in zip(points, targets):
        point.x_mm, point.y_mm = x, y
    return changed


def delete_layout_points(layout: Layout, ids: set[str]) -> None:
    removed = {point.fixture_id for point in layout.points if point.id in ids}
    layout.points[:] = [point for point in layout.points if point.id not in ids]
    remaining = {point.fixture_id for point in layout.points}
    layout.fixtures[:] = [fixture for fixture in layout.fixtures if fixture.id not in removed - remaining]


def strip_grid_sites(vertices: Iterable[Sequence[float]], step: float) -> list[tuple[GridSite, float]]:
    """List each intersection on the drawn segments with its distance from the start."""
    path = [grid_site(x, y, step) for x, y in vertices]
    if len(path) < 2 or len(set(path)) < 2:
        raise ValueError("灯带条至少需要两个不同的网格交点。")

    visited = {path[0]}
    sites = [(path[0], 0.0)]
    distance = 0.0
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        dx, dy = x1 - x0, y1 - y0
        steps = math.gcd(dx, dy)
        if not steps:
            continue
        _check_count(steps + 1)
        sx, sy = dx // steps, dy // steps
        spacing = math.hypot(sx, sy) * step
        for index in range(1, steps + 1):
            site = x0 + sx * index, y0 + sy * index
            if site not in visited:
                visited.add(site)
                sites.append((site, distance + index * spacing))
                _check_count(len(sites))
        distance += steps * spacing
    return sites


def generate_grid_strip(vertices: list[Position], sites: list[tuple[GridSite, float]], step: float, *,
                        count: int | None = None, spacing: float | None = None,
                        name: str = "灯带条") -> tuple[Fixture, list[Point]]:
    """Place a strip at intersections along its path, in wiring order."""
    if (count is None) == (spacing is None):
        raise ValueError("请选择按数量或按间距生成灯珠。")
    if count is not None:
        if not 1 <= count <= len(sites):
            raise ValueError(f"这条灯带经过 {len(sites):,} 个交点，最多可放置这么多灯珠。")
        chosen = [sites[round(index)][0] for index in np.linspace(0, len(sites) - 1, count)]
    else:
        interval = _spacing(spacing)
        chosen = []
        last = -math.inf
        for site, distance in sites:
            if distance - last >= interval - 1e-9:
                chosen.append(site)
                last = distance
    return _make_fixture(name, "strip", vertices, (grid_position(site, step) for site in chosen))


def _check_count(count: int) -> None:
    if not 1 <= count <= MAX_GENERATED_POINTS:
        raise ValueError(f"单次生成的灯珠数量必须在 1 到 {MAX_GENERATED_POINTS:,} 之间。")


def _make_fixture(
    name: str, kind: str, vertices: Iterable[Position], positions: Iterable[Position]
) -> tuple[Fixture, list[Point]]:
    fixture = Fixture(name=name, kind=kind, vertices=[list(point) for point in vertices])
    return fixture, [
        Point(x_mm=float(x), y_mm=float(y), group=name, fixture_id=fixture.id)
        for x, y in positions
    ]


def generate_strip(
    vertices: Iterable[Sequence[float]],
    *,
    count: int | None = None,
    spacing: float | None = None,
    name: str = "灯带条",
) -> tuple[Fixture, list[Point]]:
    """Distribute points in drawing order by count or by path distance."""
    if (count is None) == (spacing is None):
        raise ValueError("请选择按数量或按间距生成灯珠。")
    path: list[Position] = []
    for point in _positions(vertices):
        if not path or path[-1] != point:
            path.append(point)
    if len(path) < 2:
        raise ValueError("灯带条需要至少两个不同的折线顶点。")
    segments = np.asarray(path, dtype=np.float64)
    lengths = np.linalg.norm(np.diff(segments, axis=0), axis=1)
    distance = np.r_[0.0, lengths.cumsum()]
    total = float(distance[-1])
    if not math.isfinite(total) or total <= 0:
        raise ValueError("折线路径的总长度超出有效范围。")
    if count is not None:
        _check_count(count)
        offsets = np.linspace(0, total, count)
    else:
        step = _spacing(spacing)
        steps = total / step
        if steps >= MAX_GENERATED_POINTS:
            raise ValueError(f"当前间距会生成超过 {MAX_GENERATED_POINTS:,} 颗灯珠。")
        last = math.floor(steps + 1e-9)
        _check_count(last + 1)
        offsets = np.minimum(np.arange(last + 1) * step, total)
    return _make_fixture(
        name,
        "strip",
        path,
        zip(np.interp(offsets, distance, segments[:, 0]), np.interp(offsets, distance, segments[:, 1])),
    )


def generate_grid(
    rows: int,
    columns: int,
    spacing_x: float,
    spacing_y: float,
    *,
    kind: str = "screen",
    origin: Position = (0, 0),
    start: str = "top_left",
    direction: str = "rows",
    serpentine: bool = True,
    name: str | None = None,
) -> tuple[Fixture, list[Point]]:
    """Generate a rectangular fixture in its selected physical wiring order."""
    if kind not in {"block", "screen"}:
        raise ValueError("网格只支持灯带块和灯带屏。")
    if rows < 1 or columns < 1:
        raise ValueError("行数和列数必须大于零。")
    _check_count(rows * columns)
    if start not in {"top_left", "top_right", "bottom_left", "bottom_right"}:
        raise ValueError("请选择接线起点。")
    if direction not in {"rows", "columns"}:
        raise ValueError("请选择按行或按列接线。")
    dx, dy = _spacing(spacing_x), _spacing(spacing_y)
    x0, y0 = _positions([origin])[0]
    x1, y1 = x0 + dx * (columns - 1), y0 + dy * (rows - 1)
    _positions([(x1, y1)])
    xs = list(range(columns))
    ys = list(range(rows))
    if start.endswith("right"):
        xs.reverse()
    if start.startswith("bottom"):
        ys.reverse()
    if direction == "rows":
        cells = (
            (x, y) for i, y in enumerate(ys) for x in (xs[::-1] if serpentine and i % 2 else xs)
        )
    else:
        cells = (
            (x, y) for i, x in enumerate(xs) for y in (ys[::-1] if serpentine and i % 2 else ys)
        )
    return _make_fixture(
        name or ("灯带块" if kind == "block" else "灯带屏"),
        kind,
        [(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
        ((x0 + x * dx, y0 + y * dy) for x, y in cells),
    )


def generate_polygon(
    vertices: Iterable[Sequence[float]], spacing_x: float, spacing_y: float, *, name: str = "异形屏"
) -> tuple[Fixture, list[Point]]:
    """Fill a concave or convex polygon using an even–odd test with boundary points."""
    outline = _positions(vertices)
    if len(outline) > 1 and outline[0] == outline[-1]:
        outline.pop()
    if len(set(outline)) < 3:
        raise ValueError("闭合轮廓至少需要三个不同的顶点。")
    dx, dy = _spacing(spacing_x), _spacing(spacing_y)
    left, right = min(x for x, _ in outline), max(x for x, _ in outline)
    top, bottom = min(y for _, y in outline), max(y for _, y in outline)
    width, height = (right - left) / dx, (bottom - top) / dy
    edges = list(zip(outline, outline[1:] + outline[:1]))
    area2 = math.fsum((ax - left) * (by - top) - (bx - left) * (ay - top)
                      for (ax, ay), (bx, by) in edges)
    if not math.isfinite(area2) or abs(area2) <= 1e-9:
        raise ValueError("闭合轮廓的有效面积必须大于零。")
    if width > MAX_POLYGON_CANDIDATES or height > MAX_POLYGON_CANDIDATES:
        raise ValueError("轮廓采样网格过大，请增大间距。")
    columns, rows = math.floor(width + 1e-9) + 1, math.floor(height + 1e-9) + 1
    if columns * rows > MAX_POLYGON_CANDIDATES or columns * rows * len(edges) > 30_000_000:
        raise ValueError("轮廓采样网格过大，请增大间距或减少顶点。")
    positions = []
    candidates = np.arange(columns, dtype=np.float64) * dx + left
    for row in range(rows):
        y = top + row * dy
        inside = np.zeros(columns, dtype=bool)
        boundary = np.zeros(columns, dtype=bool)
        for (ax, ay), (bx, by) in edges:
            if math.isclose(ay, by, abs_tol=1e-9, rel_tol=0):
                if math.isclose(y, ay, abs_tol=1e-9, rel_tol=0):
                    boundary |= (candidates >= min(ax, bx) - 1e-9) & (candidates <= max(ax, bx) + 1e-9)
            elif min(ay, by) - 1e-9 <= y <= max(ay, by) + 1e-9:
                cross_x = ax + (y - ay) * (bx - ax) / (by - ay)
                boundary |= np.isclose(candidates, cross_x, atol=1e-9, rtol=0)
                if (ay > y) != (by > y):
                    inside ^= candidates < cross_x
        xs = candidates[inside | boundary]
        positions.extend((x, y) for x in (xs[::-1] if row % 2 else xs))
        if len(positions) > MAX_GENERATED_POINTS:
            raise ValueError(f"当前间距会生成超过 {MAX_GENERATED_POINTS:,} 颗灯珠。")
    _check_count(len(positions))
    return _make_fixture(name, "irregular", outline, positions)


def read_points_csv(path: str | Path) -> list[Point]:
    """Import a full point table with transactional validation before adding any rows."""
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV 文本编码应为 UTF-8 或 GB18030。") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    try:
        columns = [column.strip().lower() for column in (reader.fieldnames or [])]
    except csv.Error as exc:
        raise ValueError(f"CSV 表头格式无效：{exc}") from exc
    if len(columns) != len(set(columns)) or not set(CSV_FIELDS).issubset(columns):
        raise ValueError("CSV 需要这些列：" + ", ".join(CSV_FIELDS))
    reader.fieldnames = columns
    points = []
    try:
        for row in reader:
            try:
                if None in row or any(row[field] is None for field in CSV_FIELDS):
                    raise ValueError("列数与表头不一致。")
                x, y, group, controller, port, index = (row[field].strip() for field in CSV_FIELDS)
                address = int(index) if index else 0
                if address < 0:
                    raise ValueError("接线序号不能为负数。")
                points.append(Point(x_mm=_coordinate(x), y_mm=_coordinate(y), group=group,
                                    controller=controller, port=port, index=address))
                if len(points) > MAX_GENERATED_POINTS:
                    raise ValueError(f"单次导入最多支持 {MAX_GENERATED_POINTS:,} 颗灯珠。")
            except ValueError as exc:
                raise ValueError(f"CSV 第 {reader.line_num} 行：{exc}") from exc
    except csv.Error as exc:
        raise ValueError(f"CSV 第 {reader.line_num} 行格式无效：{exc}") from exc
    if not points:
        raise ValueError("CSV 中没有灯位。")
    return points
