"""Interactive lighting canvas and printable wiring drawings."""

from __future__ import annotations

import math
from collections import defaultdict
from copy import deepcopy
from typing import Iterable

import numpy as np
from PySide6.QtCore import QEvent, QLineF, QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QImage, QKeyEvent, QKeySequence, QMouseEvent, QPageLayout, QPainter, QPen, QPolygonF
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMessageBox, QPushButton, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate,
    QToolButton, QToolTip, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .chrome import ElidedLabel, FramelessDialog, WrappingToolbar, set_tone
from .hardware import first_available_address, hardware_address, hardware_wiring_issues, port_number, port_points, renumber_route
from .layout import (
    MAX_GENERATED_POINTS, delete_layout_points, fully_selected_fixtures, generate_grid, generate_grid_strip,
    generate_polygon, grid_site, grid_targets, move_grid_points, occupied_grid_sites, read_points_csv,
    rotate_grid_points, snap_to_grid, strip_grid_sites, translate_fixtures, validate_grid_points,
)
from .layout_icons import GROUP_COLORS, tool_icon
from .models import MAX_PORT_PIXELS, PORT_COUNT, Fixture, Layout, PlayerConfig, Point, WiringIssue


BACKGROUND = QColor("#0d131b")
INK = QColor("#dbe4f1")
ACCENT = QColor("#aef6da")
GRID = QColor("#253340")
AXIS = QColor("#344452")
PORT_COLORS = tuple(GROUP_COLORS[index] for index in (0, 1, 4, 6, 2, 5, 3, 7))
SELECTION = QColor("#ffffff")
_DOT_STAMPS = {
    radius: tuple((x, y) for x in range(-radius, radius + 1) for y in range(-radius, radius + 1)
                  if x * x + y * y <= radius * radius)
    for radius in range(1, 10)
}
POINT_TOOLS = (
    ("select", "选择／移动", "V"),
    ("point", "逐点放灯", "P"),
    ("strip", "绘制灯带条", "L"),
    ("irregular", "绘制异形屏", "I"),
)


def _title(port: tuple[str, str]) -> str:
    return f"{port[0]} / {port[1]}" if all(port) else "未分配"


def _channel_label(port: str) -> str:
    number = port_number(port)
    return f"DATA{number}" if number is not None else port


def _label_cells(box: QRectF) -> set[tuple[int, int]]:
    return {(x, y) for x in range(math.floor(box.left() / 5), math.ceil(box.right() / 5))
            for y in range(math.floor(box.top() / 5), math.ceil(box.bottom() / 5))}


def _drawing_port(point: Point, players: dict[str, str]) -> tuple[str, str]:
    controller, port = point.controller.strip(), point.port.strip()
    if not controller or not port:
        return "", ""
    number = port_number(port)
    if number is not None:
        return players.get(controller.casefold(), controller), str(number)
    return controller, port


def _ports(points: Iterable[Point], players: Iterable[PlayerConfig] = ()) -> dict[tuple[str, str], list[Point]]:
    groups = defaultdict(list)
    labels = {player.number.casefold(): player.number for player in players}
    for point in points:
        groups[_drawing_port(point, labels)].append(point)
    return {
        port: sorted(entries, key=lambda point: point.index)
        for port, entries in sorted(groups.items())
    }


def _drawing_bounds(layout: Layout, points: Iterable[Point] | None = None) -> QRectF:
    pos = [(point.x_mm, point.y_mm) for point in (layout.points if points is None else points)]
    if points is None:
        pos.extend((x, y) for fixture in layout.fixtures for x, y in fixture.vertices)
    if not pos:
        return QRectF(-100, -70, 200, 140)
    xs, ys = zip(*pos)
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def _font(painter: QPainter, pixels: int, *, bold: bool = False) -> None:
    font = QFont(painter.font())
    font.setPixelSize(pixels)
    font.setBold(bold)
    painter.setFont(font)


def _arrow(painter: QPainter, a: QPointF, b: QPointF, size: float, *, allow_short: bool = False) -> bool:
    dx, dy = b.x() - a.x(), b.y() - a.y()
    length = math.hypot(dx, dy)
    if length <= 0 or (length < size * 2.6 and not allow_short):
        return False
    dx, dy = dx / length, dy / length
    mid = a + (b - a) * .58
    rear = mid - QPointF(dx * size, dy * size)
    side = QPointF(-dy * size * .42, dx * size * .42)
    painter.drawPolyline(QPolygonF([rear + side, mid, rear - side]))
    return True


def _dimensions(painter: QPainter, area: QRectF, physical: QRectF, color: QColor) -> None:
    painter.save()
    painter.setPen(QPen(color, 1))
    _font(painter, 11)
    left, right, top, bottom = area.left(), area.right(), area.top(), area.bottom()
    if physical.width() > 0:
        y = top - 23
        painter.drawLines([QLineF(left, top - 3, left, y - 6), QLineF(right, top - 3, right, y - 6), QLineF(left, y, right, y)])
        painter.drawText(QRectF(left - 50, y - 19, area.width() + 100, 17), Qt.AlignmentFlag.AlignCenter,
                         f"{physical.width():g} mm")
    if physical.height() > 0:
        x = left - 23
        painter.drawLines([QLineF(left - 3, top, x - 6, top), QLineF(left - 3, bottom, x - 6, bottom), QLineF(x, top, x, bottom)])
        painter.translate(x - 3, (top + bottom) / 2)
        painter.rotate(-90)
        painter.drawText(QRectF(-area.height() / 2 - 45, -16, area.height() + 90, 15),
                         Qt.AlignmentFlag.AlignCenter, f"{physical.height():g} mm")
    painter.restore()


def _port_color(number: int, *, dark: bool) -> QColor:
    color = QColor(PORT_COLORS[number % len(PORT_COLORS)])
    return color if dark else color.darker(180)


def output_color(device: int, channel: int) -> str:
    return PORT_COLORS[(device * PORT_COUNT + channel - 1) % len(PORT_COLORS)]


def _paint_wiring(painter: QPainter, layout: Layout, ports: dict, project, port_filter=None, *,
                  dark: bool, point_numbers: bool = True, dimensions: bool = True,
                  highlight: QColor | None = None) -> None:
    painter.save()
    text = INK if dark else QColor("#26313c")
    neutral = QColor("#8090aa") if dark else QColor("#728091")
    visible = painter.window().adjusted(-30, -30, 30, 30)
    if port_filter is None:
        painter.setPen(QPen(neutral, .8, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        _font(painter, 11, bold=True)
        for fixture in layout.fixtures:
            outline = QPolygonF([project(x, y) for x, y in fixture.vertices])
            if not len(outline):
                continue
            if fixture.kind == "strip":
                painter.drawPolyline(outline)
            else:
                painter.drawPolygon(outline)
            anchor = outline.boundingRect().topLeft() + QPointF(3, -5)
            painter.drawText(anchor, fixture.name)

    occupied = set()
    _font(painter, 10)
    for number, (port, route) in enumerate(ports.items()):
        if port_filter is not None and port != port_filter:
            continue
        color = highlight or (_port_color(number, dark=dark) if all(port) else neutral)
        coords = [project(point.x_mm, point.y_mm) for point in route]
        wired = [(point, pos) for point, pos in zip(route, coords) if all(port) and point.index > 0]
        if len(wired) > 1:
            painter.setPen(QPen(color, .85))
            painter.drawPolyline(QPolygonF([pos for _, pos in wired]))
            arrow_drawn = False
            for (_, a), (_, b) in zip(wired, wired[1:]):
                if visible.contains(a.toPoint()) or visible.contains(b.toPoint()):
                    arrow_drawn |= _arrow(painter, a, b, 5.2)
            if not arrow_drawn:
                stride = max(1, len(wired) // 8)
                for index in range(0, len(wired) - 1, stride):
                    a, b = wired[index][1], wired[index + 1][1]
                    if visible.contains(a.toPoint()) or visible.contains(b.toPoint()):
                        _arrow(painter, a, b, 4, allow_short=True)
        painter.setPen(QPen(color, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPoints(QPolygonF(coords))
        painter.setPen(QPen(color, .8))
        endpoints = []
        if wired:
            endpoints.append((wired[0][1], f"{_title(port)} · {wired[0][0].index} 起点"))
            if len(wired) > 1:
                endpoints.append((wired[-1][1], f"{wired[-1][0].index} 末端"))
        if point_numbers:
            for point, pos in wired[1:-1]:
                cell = (int(pos.x() // 32), int(pos.y() // 20))
                if not visible.contains(pos.toPoint()) or cell in occupied:
                    continue
                occupied.add(cell)
                painter.drawText(pos + QPointF(6, -5), str(point.index))
        _font(painter, 11, bold=True)
        for pos, label in endpoints:
            painter.drawText(pos + QPointF(6, 13), label)
        _font(painter, 10)

    relevant = None if port_filter is None else ports.get(port_filter, [])
    if dimensions and (relevant or (relevant is None and layout.points)):
        actual = _drawing_bounds(layout, relevant)
        diagram = QRectF(project(actual.left(), actual.top()), project(actual.right(), actual.bottom()))
        _dimensions(painter, diagram, actual, text)
    painter.restore()


class LayoutCanvas(QWidget):
    """One pan/zoom canvas for editing, preview and read-only construction diagrams."""

    changed = Signal(str, object)
    selected = Signal()
    draw_requested = Signal(str, list)
    pointer_moved = Signal(float, float)
    placement_issue = Signal(str)

    def __init__(self, layout: Layout, parent: QWidget | None = None, *, read_only: bool = False, stage: bool = False,
                 layout_draft: bool = False):
        super().__init__(parent)
        self.layout = layout
        self.read_only = read_only
        self.stage = stage
        self.layout_draft = layout_draft
        self.construction = False
        self.port_filter = None
        self.highlight_port: tuple[str, str] | None = None
        self._glow_enabled = stage
        self._preview_groups: set[str] | None = None
        self._preview_visible: np.ndarray | None = None
        self._stage_groups: dict[str, np.ndarray] = {}
        self._stage_bounds: dict[str, QRectF] = {}
        self.mode = "select"
        self.selection: set[str] = set()
        self.draft: list[tuple[float, float]] = []
        self.pointer = QPointF()
        self.center = QPointF()
        self.scale = 2.0
        self._fit_pending = True
        self._positions = np.empty((0, 2))
        self._screen_positions = np.empty((0, 2))
        self._projection_key = None
        self._port_points = {}
        self._wire_paths: dict[tuple[str, str], tuple[QColor, np.ndarray]] = {}
        self._edit_colors = np.empty((0, 3), dtype=np.uint8)
        self.show_numbers = True
        self._address_labels: list[str] = []
        self._port_leads: list[tuple[int, str, QColor]] = []
        self._colors: np.ndarray | None = None
        self._pixels = np.empty((0, 0, 4), dtype=np.uint8)
        self._mouse_anchor: QPointF | None = None
        self._pan_center: QPointF | None = None
        self._drag_positions: list[tuple[Point, float, float]] = []
        self._fixed_grid_sites: set[tuple[int, int]] = set()
        self._grid_sites: set[tuple[int, int]] = set()
        self._drag_blocked = False
        self._marquee: QRectF | None = None
        self._selection_base: set[str] = set()
        self._last_drag_offset = QPointF()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(260, 200)
        self.refresh_geometry()

    def set_layout(self, layout: Layout) -> None:
        self.layout = layout
        self._colors = None
        self.highlight_port = None
        self.selection.clear()
        self.draft.clear()
        self.refresh_geometry()
        if self.isVisible():
            self.fit()
        else:
            self._fit_pending = True

    def set_colors(self, rgb: np.ndarray | None) -> None:
        values = np.asarray(rgb, dtype=np.uint8) if rgb is not None else None
        self._colors = values if values is not None and values.shape == (len(self.layout.points), 3) else None
        self.update()

    def set_glow(self, enabled: bool) -> None:
        if enabled != self._glow_enabled:
            self._glow_enabled = enabled
            self.update()

    def set_preview_groups(self, groups: set[str] | None) -> None:
        if groups != self._preview_groups:
            self._preview_groups = set(groups) if groups is not None else None
            self._refresh_preview_visibility()
            self.update()

    def _refresh_preview_visibility(self) -> None:
        if self._preview_groups is None:
            self._preview_visible = None
            return
        self._preview_visible = np.zeros(len(self._positions), dtype=bool)
        for group in self._preview_groups:
            if group in self._stage_groups:
                self._preview_visible[self._stage_groups[group]] = True

    def refresh_geometry(self, *, update_routes: bool = True) -> None:
        self._positions = np.asarray([(p.x_mm, p.y_mm) for p in self.layout.points], dtype=np.float64).reshape(-1, 2)
        if self.stage:
            groups = defaultdict(list)
            for index, point in enumerate(self.layout.points):
                groups[point.group].append(index)
            self._stage_groups = {group: np.asarray(indices, dtype=np.intp) for group, indices in groups.items()}
            self._stage_bounds.clear()
            for group, indices in self._stage_groups.items():
                projected = self._positions[indices]
                self._stage_bounds[group] = QRectF(QPointF(*projected.min(axis=0)), QPointF(*projected.max(axis=0)))
            self._refresh_preview_visibility()
        elif update_routes:
            self._port_points = _ports(self.layout.points, self.layout.players)
            if not self.read_only or self.layout_draft:
                self._refresh_addresses()
            if not self.read_only:
                self._grid_sites = occupied_grid_sites(self.layout.points, self.layout.grid_mm)
        self._projection_key = None
        self.update()

    def _refresh_addresses(self) -> None:
        self._address_labels = [str(point.index) if point.index > 0 and point.controller.strip() and point.port.strip() else "–"
                                for point in self.layout.points]
        positions = {point.id: index for index, point in enumerate(self.layout.points)}
        devices = {player.number.casefold(): index for index, player in enumerate(self.layout.players)}
        self._wire_paths.clear()
        self._edit_colors = np.empty((len(self.layout.points), 3), dtype=np.uint8)
        self._edit_colors[:] = (ACCENT.red(), ACCENT.green(), ACCENT.blue())
        if self.layout_draft:
            names = dict.fromkeys(point.group for point in self.layout.points)
            colors = {name: QColor(GROUP_COLORS[i % len(GROUP_COLORS)]).getRgb()[:3] for i, name in enumerate(names)}
            self._edit_colors[:] = [colors[point.group] for point in self.layout.points]
        self._port_leads = []
        for number, (port, route) in enumerate(self._port_points.items()):
            if not all(port):
                continue
            addressed = [point for point in route if point.index > 0]
            device, channel = devices.get(port[0].casefold()), port_number(port[1])
            color = (QColor(output_color(device, channel)) if device is not None and channel is not None
                     else _port_color(number, dark=True))
            if addressed:
                indices = np.asarray([positions[point.id] for point in addressed], dtype=np.intp)
                self._wire_paths[port] = color, indices
                self._edit_colors[indices] = (color.red(), color.green(), color.blue())
                lead = addressed[0]
                label = f"播放器 {port[0]} / {_channel_label(port[1])}   #{lead.index}"
                self._port_leads.append((positions[lead.id], label, color))

    def refresh_coordinates(self) -> None:
        self.refresh_geometry(update_routes=False)
        self.refresh_grid()

    def refresh_grid(self) -> None:
        self._grid_sites = occupied_grid_sites(self.layout.points, self.layout.grid_mm)
        self.update()

    def set_show_numbers(self, visible: bool) -> None:
        self.show_numbers = visible
        self.update()

    def select(self, ids: Iterable[str]) -> None:
        self.selection = set(ids)
        self.selected.emit()
        self.update()

    def _active_points(self) -> list[Point] | None:
        return None if self.port_filter is None else self._port_points.get(self.port_filter, [])

    def fit(self, points: Iterable[Point] | None = None) -> None:
        if self.width() <= 260 and not self.isVisible():
            self._fit_pending = True
            return
        target = self._active_points() if points is None else points
        bounds = _drawing_bounds(self.layout, target)
        self.center = bounds.center()
        margin = 135 if self.construction else min(105, min(self.width(), self.height()) * .22) if self.stage else 100
        self.scale = max(1e-8, min((self.width() - margin) / max(20, bounds.width()),
                                   (self.height() - margin) / max(20, bounds.height()), 45.0))
        self._fit_pending = False
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._fit_pending:
            self.fit()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.draft.clear()
        self.setCursor(Qt.CursorShape.CrossCursor if mode != "select" else Qt.CursorShape.ArrowCursor)
        self.update()

    def world(self, screen: QPointF) -> QPointF:
        return (screen - QPointF(self.width() / 2, self.height() / 2)) / self.scale + self.center

    def project(self, x: float, y: float) -> QPointF:
        return (QPointF(x, y) - self.center) * self.scale + QPointF(self.width() / 2, self.height() / 2)

    def _snapped_pointer(self) -> tuple[float, float]:
        world = self.world(self.pointer)
        return snap_to_grid(world.x(), world.y(), self.layout.grid_mm)

    def _screen(self) -> np.ndarray:
        key = (self.width(), self.height(), self.scale, self.center.x(), self.center.y())
        if key != self._projection_key:
            self._screen_positions = ((self._positions - (self.center.x(), self.center.y())) * self.scale
                                      + (self.width() / 2, self.height() / 2))
            self._projection_key = key
        return self._screen_positions

    def _grid(self, painter: QPainter) -> None:
        top_left = self.world(QPointF())
        bottom_right = self.world(QPointF(self.width(), self.height()))
        if self.read_only:
            desired_step = (31 if self.stage else 45) / self.scale
            decade = 10 ** math.floor(math.log10(desired_step))
            step = next((factor * decade for factor in (1, 2, 5, 10) if factor * decade >= desired_step), 10 * decade)
            label = f"网格 {step:g} mm"
        else:
            pitch = self.layout.grid_mm
            stride = max(1, math.ceil(8 / (pitch * self.scale)))
            step = stride * pitch
            label = f"交点间距 {pitch:g} mm"
        x_count = math.ceil((bottom_right.x() - top_left.x()) / step) + 1
        y_count = math.ceil((bottom_right.y() - top_left.y()) / step) + 1
        x0, y0 = math.floor(top_left.x() / step) * step, math.floor(top_left.y() / step) * step
        lines = []
        for i in range(x_count):
            x = self.project(x0 + i * step, 0).x()
            lines.append(QLineF(x, 0, x, self.height()))
        for i in range(y_count):
            y = self.project(0, y0 + i * step).y()
            lines.append(QLineF(0, y, self.width(), y))
        painter.setPen(QPen(QColor("#192632") if self.stage else GRID, 1))
        painter.drawLines(lines)
        origin = self.project(0, 0)
        painter.setPen(QPen(QColor("#22303b") if self.stage else AXIS, 1))
        painter.drawLines([QLineF(origin.x(), 0, origin.x(), self.height()), QLineF(0, origin.y(), self.width(), origin.y())])
        if self.construction:
            _font(painter, 10)
            painter.setPen(QColor("#8e9bb0"))
            painter.drawText(12, self.height() - 12, label)

    def _outlines(self, painter: QPainter) -> None:
        if self.port_filter is not None:
            return
        for fixture in self.layout.fixtures:
            vertices = [self.project(x, y) for x, y in fixture.vertices]
            if len(vertices) < 2:
                continue
            painter.setPen(QPen(QColor("#35604d"), 1))
            if fixture.kind == "strip":
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolyline(QPolygonF(vertices))
            else:
                painter.setBrush(QColor(78, 204, 159, 13))
                painter.drawPolygon(QPolygonF(vertices))

    def _paint_stage_outlines(self, painter: QPainter) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for number, (group, bounds) in enumerate(self._stage_bounds.items()):
            start = self.project(bounds.left(), bounds.top())
            end = self.project(bounds.right(), bounds.bottom())
            color = QColor(GROUP_COLORS[number % len(GROUP_COLORS)])
            color.setAlpha(35 if self._preview_groups is not None and group not in self._preview_groups else 95)
            painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(QRectF(start, end).adjusted(-7, -7, 7, 7), 3, 3)

    def _paint_layout_wires(self, painter: QPainter) -> None:
        screen = self._screen()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for color, indices in self._wire_paths.values():
            if len(indices) > 1:
                line = QColor(color)
                line.setAlpha(56 if self.highlight_port is not None else 144)
                painter.setPen(QPen(line, 1))
                painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in screen[indices]]))

    def _paint_colors(self, painter: QPainter) -> None:
        screen = self._screen()
        width, height = self.width(), self.height()
        if not width or not height:
            return
        if self._pixels.shape[:2] != (height, width):
            self._pixels = np.zeros((height, width, 4), dtype=np.uint8)
        else:
            self._pixels.fill(0)
        x, y = np.rint(screen).astype(np.intp).T
        rgba = np.full((len(x), 4), 255, dtype=np.uint8)
        rgba[:, :3] = self._colors[:, ::-1] if self._colors is not None else (ACCENT.blue(), ACCENT.green(), ACCENT.red())
        radius = 1
        if (not self.read_only or self.layout_draft) and self._colors is None:
            rgba[:, :3] = self._edit_colors[:, ::-1]
            radius = 2 if len(x) <= 2000 else 1
        if self.stage:
            dense = len(x) > 2000
            radius = max(1, min(2 if dense else 5, round(self.scale * self.layout.grid_mm * .38)))
            if self._colors is None:
                rgba[:, :3] = (53, 43, 32)
            if self._preview_visible is not None:
                rgba[~self._preview_visible, :3] = (27, 21, 15)
            if self._glow_enabled and self._colors is not None:
                strength = self._colors.max(axis=1)
                bright = strength > 0
                if self._preview_visible is not None:
                    bright &= self._preview_visible
                if bright.any():
                    gx, gy = x[bright], y[bright]
                    # Ramp the halo with the LED output so a dimming animation never toggles it on or off abruptly.
                    intensity = strength[bright].astype(np.uint16)
                    colors = rgba[bright, :3].astype(np.uint16)
                    self._stamp_glow(gx, gy, colors, intensity, 38 if dense else 43, 3 if dense else radius + 4)
                    if not dense:
                        self._stamp_glow(gx, gy, colors, intensity, 73, radius + 2)
        self._stamp_lights(x, y, rgba, radius)
        image = QImage(self._pixels.data, width, height, self._pixels.strides[0], QImage.Format.Format_ARGB32_Premultiplied)
        painter.drawImage(0, 0, image)

    def _stamp_glow(self, x: np.ndarray, y: np.ndarray, colors: np.ndarray, intensity: np.ndarray,
                    max_opacity: int, radius: int) -> None:
        alpha = (intensity * max_opacity + 127) // 255
        glow = np.empty((len(alpha), 4), dtype=np.uint8)
        glow[:, :3] = (colors * alpha[:, None] + 127) // 255
        glow[:, 3] = alpha
        if len(x) > 2000 and self._stamp_dense_glow(x, y, glow, radius):
            return
        self._stamp_lights(x, y, glow, radius, merge_glow=True)

    def _stamp_dense_glow(self, x: np.ndarray, y: np.ndarray, glow: np.ndarray, radius: int) -> bool:
        height, width = self._pixels.shape[:2]
        visible = (x >= -radius) & (x < width + radius) & (y >= -radius) & (y < height + radius)
        if not visible.any():
            return True
        x, y = x[visible], y[visible]
        left, right = int(x.min()), int(x.max()) + 1
        top, bottom = int(y.min()), int(y.max()) + 1
        if (right - left) * (bottom - top) > 16 * len(x):
            return False

        # Combine coincident centers once, then apply the same circular stamp to their image.
        centers = np.zeros((bottom - top, right - left, 4), dtype=np.uint8)
        np.maximum.at(centers, (y - top, x - left), glow[visible])
        for dx, dy in _DOT_STAMPS[radius]:
            x0, x1 = max(0, left + dx), min(width, right + dx)
            y0, y1 = max(0, top + dy), min(height, bottom + dy)
            if x0 < x1 and y0 < y1:
                target = self._pixels[y0:y1, x0:x1]
                source = centers[y0 - top - dy:y1 - top - dy, x0 - left - dx:x1 - left - dx]
                np.maximum(target, source, out=target)
        return True

    def _stamp_lights(self, x: np.ndarray, y: np.ndarray, rgba: np.ndarray, radius: int,
                      *, merge_glow: bool = False) -> None:
        height, width = self._pixels.shape[:2]
        for dx, dy in _DOT_STAMPS[radius]:
            col, row = x + dx, y + dy
            visible = (col >= 0) & (col < width) & (row >= 0) & (row < height)
            pixels = row[visible], col[visible]
            if merge_glow:
                # Keep neighboring halos visible when a dim light overlaps them.
                np.maximum.at(self._pixels, pixels, rgba[visible])
            else:
                self._pixels[pixels] = rgba[visible]

    def _paint_selection(self, painter: QPainter) -> None:
        if not self.selection:
            return
        painter.setPen(QPen(SELECTION, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for point, (x, y) in zip(self.layout.points, self._screen()):
            if point.id in self.selection:
                painter.drawRect(QRectF(x - 5, y - 5, 10, 10))

    def _paint_addresses(self, painter: QPainter) -> None:
        screen = self._screen()
        bounds = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        occupied: set[tuple[int, int]] = set()
        badges = []
        leads = set()
        _font(painter, 11, bold=True)
        metrics = painter.fontMetrics()
        for index, label, color in self._port_leads:
            leads.add(index)
            pos = QPointF(*screen[index])
            if not bounds.adjusted(-5, -5, 5, 5).contains(pos):
                continue
            text = metrics.elidedText(label, Qt.TextElideMode.ElideMiddle, int(bounds.width()) - 18)
            width = metrics.horizontalAdvance(text) + 14
            offsets = ((10, -43), (10, 9), (-width - 10, -43), (-width - 10, 9))
            for dx, dy in offsets:
                x = min(max(pos.x() + dx, bounds.left()), bounds.right() - width)
                y = min(max(pos.y() + dy, bounds.top()), bounds.bottom() - 18)
                box = QRectF(x, y, width, 18)
                cells = _label_cells(box.adjusted(-2, -2, 2, 2))
                if occupied.isdisjoint(cells):
                    break
            occupied.update(cells)
            badges.append((pos, box, text, color))

        if self.show_numbers:
            self._paint_numbers(painter, screen, bounds, occupied, leads)

        _font(painter, 11, bold=True)
        for pos, box, text, color in badges:
            painter.setPen(QPen(color, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(pos, 5, 5)
            anchor = QPointF(min(max(pos.x(), box.left()), box.right()), min(max(pos.y(), box.top()), box.bottom()))
            if not box.contains(pos):
                painter.drawLine(QLineF(pos, anchor))
            painter.setBrush(QColor("#171e28"))
            painter.drawRoundedRect(box, 4, 4)
            painter.drawText(box.adjusted(7, 0, -7, 0), Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_numbers(self, painter: QPainter, screen: np.ndarray, bounds: QRectF,
                       occupied: set[tuple[int, int]], leads: set[int]) -> None:
        _font(painter, 10)
        metrics = painter.fontMetrics()
        visible = np.flatnonzero((screen[:, 0] >= bounds.left()) & (screen[:, 0] <= bounds.right())
                                 & (screen[:, 1] >= bounds.top()) & (screen[:, 1] <= bounds.bottom()))
        selected = []
        if 0 < len(self.selection) <= 128:
            selected = [index for index in visible if self.layout.points[index].id in self.selection]
        if len(visible) > 800:
            x_cells, y_cells = (screen[visible] / (18, 14)).astype(np.intp).T
            _, first, counts = np.unique(x_cells + y_cells * (self.width() // 18 + 2), return_index=True, return_counts=True)
            if len(first) * 3 < len(visible):
                painter.setPen(QColor("#8e9bb0"))
                painter.drawText(bounds.adjusted(0, 6, -9, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                                 "放大查看密集处编号 · 悬停查看灯珠")
            visible = visible[np.sort(first[counts <= 3])]
        for index in dict.fromkeys([*selected, *visible]):
            if index in leads:
                continue
            label = self._address_labels[index]
            x, y = screen[index]
            width = metrics.horizontalAdvance(label) + 2
            box = QRectF(x - width / 2, y - 17, width, 13)
            cells = _label_cells(box)
            if not bounds.contains(box) or not occupied.isdisjoint(cells):
                continue
            occupied.update(cells)
            painter.setPen(INK if label != "–" else QColor("#71849f"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)

    def _paint_draft(self, painter: QPainter) -> None:
        if not self.draft:
            return
        vertices = [self.project(x, y) for x, y in self.draft]
        painter.setPen(QPen(ACCENT, 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pointer = self.project(*self._snapped_pointer())
        painter.drawPolyline(QPolygonF(vertices + [pointer]))
        if self.mode == "irregular" and len(vertices) >= 2:
            painter.drawLine(pointer, vertices[0])
        painter.setPen(QPen(ACCENT, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPoints(QPolygonF(vertices))

    def _paint_intersection(self, painter: QPainter) -> None:
        x, y = self._snapped_pointer()
        point = self.project(x, y)
        occupied = self.mode == "point" and grid_site(x, y, self.layout.grid_mm) in self._grid_sites
        painter.setPen(QPen(QColor("#fb8e9d") if occupied else ACCENT, 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(point, 5, 5)
        painter.drawLine(point - QPointF(8, 0), point + QPointF(8, 0))
        painter.drawLine(point - QPointF(0, 8), point + QPointF(0, 8))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d131b") if self.stage else BACKGROUND)
        self._grid(painter)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.construction:
            _paint_wiring(painter, self.layout, self._port_points, self.project, self.port_filter, dark=True)
        elif self.stage:
            self._paint_stage_outlines(painter)
            if len(self._positions):
                self._paint_colors(painter)
            else:
                _font(painter, 13)
                painter.setPen(QColor("#9aaabb"))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "导入布灯图或添加灯位后即可预览")
        else:
            self._outlines(painter)
            if not self.read_only or self.layout_draft:
                self._paint_layout_wires(painter)
            if len(self._positions):
                self._paint_colors(painter)
            elif not self.read_only:
                _font(painter, 14)
                painter.setPen(QColor("#a6b1c4"))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "选择布灯工具，开始添加灯位")
            self._paint_selection(painter)
            self._paint_draft(painter)
            if self.highlight_port is not None:
                color, _ = self._wire_paths.get(self.highlight_port, (ACCENT, ()))
                _paint_wiring(painter, self.layout, self._port_points, self.project, self.highlight_port, dark=True,
                              point_numbers=False, dimensions=False, highlight=color)
            if (not self.read_only or self.layout_draft) and self._address_labels:
                self._paint_addresses(painter)
            if not self.read_only and self.mode != "select" and self.underMouse():
                self._paint_intersection(painter)
            if self._marquee is not None:
                painter.setPen(QPen(ACCENT, 1))
                painter.setBrush(QColor(98, 229, 188, 28))
                painter.drawRect(self._marquee)
        painter.end()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip and not self.read_only:
            point = self._nearest(QPointF(event.pos()))
            if point is not None:
                assigned = point.index > 0 and point.controller.strip() and point.port.strip()
                address = f"灯珠 #{point.index} · 播放器 {point.controller} / {_channel_label(point.port)}" if assigned else "灯珠 · 未分配地址"
                group = f"\n分组 {point.group}" if point.group else ""
                QToolTip.showText(event.globalPos(), address + group, self)
                return True
            QToolTip.hideText()
        return super().event(event)

    def _nearest(self, position: QPointF) -> Point | None:
        if not self.layout.points:
            return None
        distance = self._screen() - (position.x(), position.y())
        squared = np.sum(distance * distance, axis=1)
        index = int(np.argmin(squared))
        return self.layout.points[index] if squared[index] <= 9 ** 2 else None

    def finish_drawing(self) -> None:
        if self.draft:
            self.draw_requested.emit(self.mode, list(self.draft))

    def delete_selection(self) -> None:
        if self.read_only or not self.selection:
            return
        delete_layout_points(self.layout, self.selection)
        self.select(())
        self._colors = None
        self.refresh_geometry()
        self.changed.emit("layout", None)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        button = event.button()
        if button == Qt.MouseButton.RightButton and self.draft and not self.read_only:
            self.finish_drawing()
            return
        is_pan = button in {Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton} or self.read_only
        if is_pan:
            self._pan_center = QPointF(self.center)
            self._mouse_anchor = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if button != Qt.MouseButton.LeftButton:
            return
        self.pointer = event.position()
        if self.mode == "point":
            x, y = self._snapped_pointer()
            if grid_site(x, y, self.layout.grid_mm) in self._grid_sites:
                self.placement_issue.emit(f"交点 ({x:g}, {y:g}) 已有灯珠。")
                return
            point = Point(x_mm=x, y_mm=y)
            self.layout.points.append(point)
            self.select([point.id])
            self._colors = None
            self.refresh_geometry()
            self.changed.emit("layout", None)
        elif self.mode in {"strip", "irregular"}:
            position = self._snapped_pointer()
            if not self.draft or self.draft[-1] != position:
                self.draft.append(position)
            self.update()
        else:
            self._mouse_anchor = self.pointer
            point = self._nearest(self.pointer)
            modifiers = event.modifiers()
            additive = bool(modifiers & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier))
            if point is None:
                self._selection_base = set(self.selection) if additive else set()
                self.select(self._selection_base)
                self._marquee = QRectF(self.pointer, self.pointer)
            elif additive:
                self.select(self.selection ^ {point.id})
            else:
                if point.id not in self.selection:
                    self.select([point.id])
                self._drag_positions = [(p, p.x_mm, p.y_mm) for p in self.layout.points if p.id in self.selection]
                self._fixed_grid_sites = occupied_grid_sites(
                    (p for p in self.layout.points if p.id not in self.selection), self.layout.grid_mm,
                )
                self._last_drag_offset = QPointF()
                self._drag_blocked = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.pointer = event.position()
        world = self.world(self.pointer)
        position = self._snapped_pointer() if not self.read_only and self.mode != "select" else (world.x(), world.y())
        self.pointer_moved.emit(*position)
        if self._mouse_anchor is not None:
            if self._pan_center is not None:
                self.center = self._pan_center - (self.pointer - self._mouse_anchor) / self.scale
            elif self._marquee is not None:
                self._marquee = QRectF(self._mouse_anchor, self.pointer).normalized()
                screen = self._screen()
                box = self._marquee
                masked = ((screen[:, 0] >= box.left()) & (screen[:, 0] <= box.right())
                          & (screen[:, 1] >= box.top()) & (screen[:, 1] <= box.bottom()))
                self.select(self._selection_base | {self.layout.points[i].id for i in np.flatnonzero(masked)})
            elif self._drag_positions:
                raw = (self.pointer - self._mouse_anchor) / self.scale
                offset = QPointF(*snap_to_grid(raw.x(), raw.y(), self.layout.grid_mm))
                if offset != self._last_drag_offset:
                    self._last_drag_offset = offset
                    targets = None if offset.isNull() else self._grid_targets(self._drag_positions, offset, self._fixed_grid_sites)
                    self._drag_blocked = not offset.isNull() and targets is None
                    for i, (point, x, y) in enumerate(self._drag_positions):
                        point.x_mm, point.y_mm = targets[i] if targets is not None else (x, y)
                    self.refresh_geometry(update_routes=False)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if not self.read_only and self.mode != "select":
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_positions:
            if self._drag_blocked:
                self.placement_issue.emit("目标交点已有灯珠，请移动到空位。")
            elif not self._last_drag_offset.isNull():
                offset = self._last_drag_offset
                translate_fixtures(fully_selected_fixtures(self.layout, self.selection), (offset.x(), offset.y()))
                self.refresh_coordinates()
                self.changed.emit("geometry", [point for point, _, _ in self._drag_positions])
        self._drag_positions.clear()
        self._mouse_anchor = self._pan_center = self._marquee = None
        self.setCursor(Qt.CursorShape.CrossCursor if self.mode != "select" else Qt.CursorShape.ArrowCursor)
        self.update()

    def _grid_targets(self, positions: list[tuple[Point, float, float]], offset: QPointF,
                      occupied: set[tuple[int, int]]) -> list[tuple[float, float]] | None:
        try:
            return grid_targets(((x + offset.x(), y + offset.y()) for _, x, y in positions), self.layout.grid_mm, occupied)
        except ValueError:
            return None

    def rotate_selection(self) -> None:
        if self.read_only or self.mode != "select" or not self.selection or self._mouse_anchor is not None:
            return
        points = [point for point in self.layout.points if point.id in self.selection]
        if not points:
            return
        try:
            changed = rotate_grid_points(self.layout, points)
        except ValueError as error:
            self.placement_issue.emit(f"无法旋转选区。{error} 可按 K 对齐网格。")
            return
        if changed:
            self.refresh_coordinates()
            self.changed.emit("geometry", points)

    def align_selection(self) -> None:
        if self.read_only:
            return
        if not self.selection:
            self.placement_issue.emit("请先选择要对齐的灯珠。")
            return
        points = [p for p in self.layout.points if p.id in self.selection]
        try:
            changed = move_grid_points(self.layout, points, (0, 0))
        except ValueError:
            self.placement_issue.emit("对齐后会有灯珠占用同一交点，请分开移动。")
            return
        if changed:
            self.refresh_coordinates()
            self.changed.emit("geometry", points)

    def wheelEvent(self, event) -> None:
        before = self.world(event.position())
        self.scale = max(1e-8, min(300.0, self.scale * 1.20 ** (event.angleDelta().y() / 120)))
        self.center += before - self.world(event.position())
        self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if self.read_only:
            super().keyPressEvent(event)
        elif key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.draft:
            self.finish_drawing()
        elif key == Qt.Key.Key_Escape:
            self.draft.clear()
            self.select(())
        elif key == Qt.Key.Key_Backspace and self.draft:
            self.draft.pop()
            self.update()
        elif key in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}:
            self.delete_selection()
        elif key == Qt.Key.Key_Space and event.modifiers() == Qt.KeyboardModifier.NoModifier and self.mode == "select":
            if not event.isAutoRepeat():
                self.rotate_selection()
            event.accept()
        elif key == Qt.Key.Key_A and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.select(point.id for point in self.layout.points)
        else:
            super().keyPressEvent(event)


def _real(value: float, minimum: float = -1_000_000, maximum: float = 1_000_000) -> QDoubleSpinBox:
    field = QDoubleSpinBox()
    field.setDecimals(3)
    field.setRange(minimum, maximum)
    field.setValue(value)
    field.setSuffix(" mm")
    return field


def _integer(value: int, minimum: int = 1, maximum: int = MAX_GENERATED_POINTS) -> QSpinBox:
    field = QSpinBox()
    field.setRange(minimum, maximum)
    field.setValue(value)
    return field


def _combo(options: Iterable[tuple[str, object]]) -> QComboBox:
    field = QComboBox()
    for title, value in options:
        field.addItem(title, value)
    return field


def _form(parent: QWidget, title: str) -> tuple[QDialog, QFormLayout]:
    dialog = FramelessDialog(parent, resizable=False)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(340)
    content = QWidget()
    frame = QVBoxLayout(content)
    form = QFormLayout()
    frame.addLayout(form)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    frame.addWidget(buttons)
    dialog.set_client_widget(content)
    return dialog, form


_PORT_KEY = Qt.ItemDataRole.UserRole
_PORT_MAX_ADDRESS = _PORT_KEY + 1
_DEVICE_CONFIRMED = _PORT_KEY + 2
_PORT_COLOR = _PORT_KEY + 3


def port_load_tone(used: int, capacity: int, maximum: int) -> str:
    return "error" if maximum > capacity or used > capacity else "normal"


class _PortCardDelegate(QStyledItemDelegate):
    """A device card header followed by four clickable port loads."""

    def sizeHint(self, option, index):
        return QSize(210, 45 if index.parent().isValid() else 36)

    def paint(self, painter, option, index):
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        child = index.parent().isValid()
        last = child and index.row() == index.model().rowCount(index.parent()) - 1
        row = QRectF(option.rect).adjusted(2, 0, -3, 0)
        surface = row.adjusted(0, -8 if child else 3, 0, -5 if last else 8)
        painter.setPen(QColor("#293442"))
        painter.setBrush(QColor("#111820"))
        painter.drawRoundedRect(surface, 8, 8)
        if child:
            self._paint_port(painter, option, index, row)
        else:
            self._paint_device(painter, index, row)
        painter.restore()

    @staticmethod
    def _paint_device(painter, index, row: QRectF) -> None:
        confirmed = bool(index.data(_DEVICE_CONFIRMED))
        title = row.adjusted(10, 4, -58, 0)
        _font(painter, 12, bold=True)
        painter.setPen(INK)
        name = painter.fontMetrics().elidedText(index.data() or "", Qt.TextElideMode.ElideRight, round(title.width()))
        painter.drawText(title, Qt.AlignmentFlag.AlignVCenter, name)
        painter.setPen(QColor("#aef6da" if confirmed else "#f4cd8a"))
        state = row.adjusted(0, 4, -10, 0)
        painter.drawText(state, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         "已确认" if confirmed else "待确认")

    @staticmethod
    def _paint_port(painter, option, index, row: QRectF) -> None:
        used, capacity = (int(index.siblingAtColumn(column).data()) for column in (1, 2))
        tone = port_load_tone(used, capacity, index.data(_PORT_MAX_ADDRESS))
        color = QColor(index.data(_PORT_COLOR))
        active = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        card = row.adjusted(6, 1, -6, -7)
        if active or hovered:
            painter.setPen(QColor("#aef6da" if active else "#293442"))
            painter.setBrush(QColor("#1e2733"))
            painter.drawRoundedRect(card, 6, 6)
        dot = QPointF(card.left() + 10, card.top() + 12)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(dot, 3.4, 3.4)
        font = QFont("Consolas")
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(INK)
        text = card.adjusted(20, 1, -8, -16)
        painter.drawText(text, Qt.AlignmentFlag.AlignVCenter, index.data())
        painter.setPen(QColor("#fb8e9d" if tone == "error" else "#9aaabb"))
        info = f"{used:,} / {capacity:,}" + (" · 停用" if not capacity else "")
        painter.drawText(text, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, info)
        meter = QRectF(card.left() + 8, card.bottom() - 10, card.width() - 16, 5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#293442"))
        painter.drawRoundedRect(meter, 2.5, 2.5)
        if used:
            fraction = min(1.0, used / capacity) if capacity else 1
            meter.setWidth(max(2, meter.width() * fraction))
            painter.setBrush(QColor("#fb8e9d") if tone == "error" else color)
            painter.drawRoundedRect(meter, 2.5, 2.5)


class LayoutEditor(QWidget):
    """Layout tools, selection and physical address editing."""

    changed = Signal(str, object)

    def __init__(self, layout: Layout, parent: QWidget | None = None, *, on_print=None, on_save_as=None,
                 show_ports=True):
        super().__init__(parent)
        self.layout = layout
        self.canvas = LayoutCanvas(layout, self)
        self._draft_canvas = None
        self.assistant_actions: dict[str, QAction] = {}
        self._canvas_stack = QStackedWidget()
        self._canvas_stack.addWidget(self.canvas)
        self._on_print = on_print or (lambda: open_layout_viewer(self.layout, self))
        self._build_canvas_hud()
        stage = QFrame()
        stage.setObjectName("panel")
        view = QVBoxLayout(stage)
        view.setContentsMargins(12, 4, 12, 12)
        view.setSpacing(5)
        self._canvas_toolbar = self._build_canvas_toolbar(on_save_as)
        view.addWidget(self._canvas_toolbar)
        self._drawing_toolbar = self._build_toolbar()
        view.addWidget(self._drawing_toolbar)
        view.addWidget(self._canvas_stack, 1)

        panel = QHBoxLayout(self)
        panel.setContentsMargins(8, 8, 8, 8)
        panel.setSpacing(8)
        panel.addWidget(stage, 1)
        self.port_panel = self._build_port_panel()
        if show_ports:
            self.port_panel.setFixedWidth(280)
            panel.addWidget(self.port_panel)

        self.canvas.changed.connect(self._emit_change)
        self.canvas.selected.connect(self._update_status)
        self.canvas.draw_requested.connect(self._draw_fixture)
        self.canvas.pointer_moved.connect(self._set_pointer_position)
        self.canvas.placement_issue.connect(self._show_hint)
        self._set_mode("select")
        self._update_status()
        self.refresh_port_status()

    def _build_canvas_hud(self) -> None:
        self.count_label = QLabel()
        self.count_label.setToolTip("灯位总数和选中数量")
        self.position_label = QLabel("X 0 mm  Y 0 mm")
        self.position_label.setObjectName("coordinates")
        self.hint = ElidedLabel()
        self.hint.setObjectName("canvasHud")
        self.hint.setMargin(8)
        self.hint.setMinimumWidth(135)
        self.hint.setMaximumWidth(455)
        self.hint.setFixedHeight(27)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        stats = QFrame()
        stats.setObjectName("canvasHud")
        stats.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        numbers = QHBoxLayout(stats)
        numbers.setContentsMargins(8, 4, 8, 4)
        numbers.setSpacing(9)
        numbers.addWidget(self.count_label)
        numbers.addWidget(self.position_label)
        hud = QHBoxLayout()
        hud.setSpacing(8)
        hud.addWidget(self.hint, 1)
        hud.addStretch()
        hud.addWidget(stats)
        overlay = QVBoxLayout(self.canvas)
        overlay.setContentsMargins(10, 10, 10, 10)
        overlay.addStretch()
        overlay.addLayout(hud)

    def _build_canvas_toolbar(self, on_save_as) -> QWidget:
        left, right = QWidget(), QWidget()
        options = QHBoxLayout(left)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(7)
        self.name_field = QLineEdit(self.layout.name)
        self.name_field.setObjectName("layoutTitle")
        self.name_field.setAccessibleName("布灯图名称")
        self.name_field.setMinimumWidth(120)
        self.name_field.setMaximumWidth(200)
        options.addWidget(self.name_field)
        self.mode_label = QLabel()
        self.mode_label.setObjectName("modeChip")
        options.addWidget(self.mode_label)
        options.addStretch()
        actions = QHBoxLayout(right)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self._tool("csv", "导入 CSV", "导入 CSV 灯位", "Ctrl+Shift+I", self._import_csv))
        printing = self._tool("print", "施工图", "查看／打印施工图", "Ctrl+P", self._on_print)
        if on_save_as is not None:
            save = QPushButton("另存布灯图…")
            save.clicked.connect(on_save_as)
            actions.addWidget(save)
        actions.addWidget(printing)
        bar = WrappingToolbar(left, right)
        bar.setObjectName("canvasToolbar")
        return bar

    def _build_port_panel(self) -> QWidget:
        card = QFrame()
        card.setObjectName("panel")
        port_panel = QVBoxLayout(card)
        port_panel.setContentsMargins(9, 9, 9, 9)
        port_panel.setSpacing(7)
        top = QHBoxLayout()
        label = QLabel("端口布线")
        label.setObjectName("panelTitle")
        top.addWidget(label, 1)
        self.wiring_status = QPushButton("接线检查")
        self.wiring_status.setProperty("role", "status")
        self.wiring_status.setIconSize(QSize(13, 13))
        self.wiring_status.clicked.connect(lambda: self.show_wiring_diagnostics())
        top.addWidget(self.wiring_status)
        port_panel.addLayout(top)
        self.port_tree = QTreeWidget()
        self.port_tree.setObjectName("portCards")
        self.port_tree.setColumnCount(3)
        self.port_tree.setHeaderHidden(True)
        for column in (1, 2):
            self.port_tree.setColumnHidden(column, True)
        self.port_tree.setRootIsDecorated(False)
        self.port_tree.setItemsExpandable(False)
        self.port_tree.setIndentation(0)
        self.port_tree.setMouseTracking(True)
        self.port_tree.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.port_tree.setItemDelegate(_PortCardDelegate(self.port_tree))
        self.port_tree.itemClicked.connect(self._port_clicked)
        self.port_tree.itemActivated.connect(self._locate_port)
        port_panel.addWidget(self.port_tree, 1)
        self.port_hint = QLabel()
        self.port_hint.setObjectName("secondary")
        self.port_hint.setWordWrap(True)
        port_panel.addWidget(self.port_hint)
        operations = QLabel("灯位操作")
        operations.setObjectName("panelTitle")
        port_panel.addWidget(operations)
        grid = QGridLayout()
        grid.setSpacing(5)
        for index, (icon, short, label, key, callback) in enumerate((
            ("port", "分配地址", "分配物理地址", "A", self._assign_port),
            ("set_group", "设置分组", "设置选中灯位的分组", "Shift+G", self._set_group),
            ("reverse", "反向接线", "反向所选端口接线", "R", lambda: self._renumber(reverse=True)),
            ("renumber", "从 1 重编", "重新编号所选端口", "Shift+R", self._renumber),
            ("choose_group", "选择分组", "按分组选择灯位", "G", self._select_group),
            ("coordinates", "设置坐标", "设置灯位坐标", "X", self._set_coordinates),
            ("align", "对齐网格", "对齐选中灯珠到网格", "K", self.canvas.align_selection),
            ("delete", "删除灯位", "删除选中灯位", "Delete", self.canvas.delete_selection),
            ("select_all", "全选灯位", "选中全部灯位", "Ctrl+A",
             lambda: self.canvas.select(p.id for p in self.layout.points)),
            ("diagnostics", "接线检查", "查找接线问题", "F8", self.show_wiring_diagnostics),
        )):
            button = self._tool(icon, short, label, key, callback)
            grid.addWidget(button, index // 2, index % 2)
        port_panel.addLayout(grid)
        return card

    def _build_toolbar(self) -> QWidget:
        drawing, view = QWidget(), QWidget()
        tools = QHBoxLayout(drawing)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(4)
        modes = QActionGroup(self)
        modes.setExclusive(True)
        self._mode_actions = {}
        mode_info = {mode: (label, key) for mode, label, key in POINT_TOOLS}
        for mode, short in (
            ("select", "选择"), ("point", "逐点"), ("strip", "灯带条"),
            ("block", "灯带块"), ("screen", "灯带屏"), ("irregular", "异形"),
        ):
            if mode in mode_info:
                label, key = mode_info[mode]
                button = self._tool(mode, short, label, key, lambda _checked, value=mode: self._set_mode(value),
                                    toggle=True)
                action = button.defaultAction()
                modes.addAction(action)
                self._mode_actions[mode] = action
                action.toggled.connect(lambda checked, a=action, symbol=mode: a.setIcon(tool_icon(symbol, accent=checked)))
            else:
                key = "B" if mode == "block" else "M"
                button = self._tool(mode, short, f"添加{short}", key, lambda value=mode: self._grid_fixture(value))
            tools.addWidget(button)
        self.finish = self._tool("finish", "完成", "完成绘制", "Enter", self.canvas.finish_drawing)
        self.finish.defaultAction().setShortcuts([QKeySequence("Return"), QKeySequence("Enter")])
        tools.addWidget(self.finish)
        tools.addStretch()

        view_actions = QHBoxLayout(view)
        view_actions.setContentsMargins(0, 0, 0, 0)
        view_actions.setSpacing(5)
        label = QLabel("网格")
        label.setObjectName("secondary")
        view_actions.addWidget(label)
        self.grid_field = _real(self.layout.grid_mm, .001)
        self.grid_field.setKeyboardTracking(False)
        self.grid_field.setMaximumWidth(118)
        self.grid_field.setSuffix(" mm")
        self.grid_field.setToolTip("布灯交点的间距，随布灯图保存")
        self.grid_field.valueChanged.connect(self._set_grid_interval)
        view_actions.addWidget(self.grid_field)
        numbers = self._tool("numbers", "编号", "显示灯珠编号", "N", self.canvas.set_show_numbers, toggle=True)
        numbers.setProperty("toggle", "view")
        numbers.defaultAction().setChecked(True)
        view_actions.addWidget(numbers)
        view_actions.addWidget(self._tool("fit", "适应", "适应画布", "F", self.canvas.fit))
        return WrappingToolbar(drawing, view)

    def _tool(self, icon: str, short: str, label: str, key: str, callback, *, toggle: bool = False) -> QToolButton:
        action = QAction(tool_icon(icon, accent=icon in {"port", "numbers", "finish"}), short, self)
        action.setCheckable(toggle)
        action.setShortcut(QKeySequence(key))
        action.setToolTip(f"{label} [{key}]")
        action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.setAutoRepeat(False)
        if icon in {"csv", "choose_group", "diagnostics", "numbers", "fit", "select_all"}:
            action.setStatusTip(label)
            self.assistant_actions[f"layout_{icon}"] = action

        def invoke(checked: bool = False) -> None:
            self.canvas.setFocus()
            if toggle:
                callback(checked)
            else:
                callback()

        action.triggered.connect(invoke)
        self.addAction(action)
        button = QToolButton()
        button.setObjectName(f"layoutTool_{icon}")
        button.setProperty("role", "layoutTool")
        button.setDefaultAction(action)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setIconSize(QSize(15, 15))
        button.setMinimumHeight(29)
        button.setToolTip(f"{label} [{key}]")
        button.setAccessibleName(label)
        return button

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_layout(self, layout: Layout) -> None:
        self.layout = layout
        self.name_field.setText(layout.name)
        with QSignalBlocker(self.grid_field):
            self.grid_field.setValue(layout.grid_mm)
        self.canvas.set_layout(layout)
        self._set_mode("select")
        self._update_status()
        self.refresh_port_status()

    def show_layout_draft(self, layout: Layout) -> None:
        if self._draft_canvas is None:
            canvas = LayoutCanvas(layout, read_only=True, layout_draft=True)
            badge = QLabel()
            badge.setObjectName("canvasHud")
            badge.setMargin(8)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            hud = QVBoxLayout(canvas)
            hud.setContentsMargins(10, 10, 10, 10)
            hud.addWidget(badge, alignment=Qt.AlignmentFlag.AlignLeft)
            hud.addStretch()
            self._draft_canvas, self._draft_badge = canvas, badge
            self._canvas_stack.addWidget(canvas)
            self._paused_actions = [action for action in self.actions() if action.isEnabled()]
            for action in self._paused_actions:
                action.setEnabled(False)
        else:
            self._draft_canvas.set_layout(layout)
        self._draft_badge.setText(f"AI 草稿 · {len(layout.points):,} 颗灯位")
        self._canvas_stack.setCurrentWidget(self._draft_canvas)
        self._draft_canvas.fit()
        self._drawing_toolbar.setEnabled(False)
        self._canvas_toolbar.setEnabled(False)

    def end_layout_draft(self) -> None:
        if self._draft_canvas is None:
            return
        self._canvas_stack.setCurrentWidget(self.canvas)
        self._canvas_stack.removeWidget(self._draft_canvas)
        self._draft_canvas.deleteLater()
        self._draft_canvas = self._draft_badge = None
        for action in self._paused_actions:
            action.setEnabled(True)
        self._paused_actions.clear()
        self._drawing_toolbar.setEnabled(True)
        self._canvas_toolbar.setEnabled(True)

    def set_colors(self, rgb: np.ndarray | None) -> None:
        self.canvas.set_colors(rgb)

    def restore_edit(self, kind: str) -> None:
        """Refresh the editor after history restores model values in place."""
        if kind in ("all", "layout"):
            selection = self.canvas.selection.copy()
            self.set_layout(self.layout)
            self.canvas.select(selection.intersection(point.id for point in self.layout.points))
        elif kind == "geometry":
            self.canvas.refresh_coordinates()
        elif kind == "grid":
            with QSignalBlocker(self.grid_field):
                self.grid_field.setValue(self.layout.grid_mm)
            self.canvas.refresh_grid()
        elif kind in ("wiring", "devices", "settings"):
            self.refresh_port_status()
            if kind != "settings":
                self.canvas.refresh_geometry()
        elif kind == "layout_name":
            self.name_field.setText(self.layout.name)
        else:
            self.canvas.update()

    def _set_mode(self, mode: str) -> None:
        if self.canvas.mode != mode:
            self.canvas.set_mode(mode)
        self._mode_actions[mode].setChecked(True)
        self.finish.defaultAction().setEnabled(mode in {"strip", "irregular"})
        label, key = next((label, key) for value, label, key in POINT_TOOLS if value == mode)
        self.mode_label.setText(f"{label} [{key}]")
        self._show_mode_hint()

    def _show_mode_hint(self) -> None:
        hints = {
            "select": "框选后按空格旋转 90° · 拖动吸附交点 · K 对齐 · 滚轮缩放 · 中键平移",
            "point": "单击交点放灯",
            "strip": "依次点击网格交点画灯带，按 Enter 完成",
            "irregular": "依次点击网格交点画轮廓，按 Enter 闭合",
        }
        self._show_hint(hints[self.canvas.mode])

    def _show_hint(self, text: str) -> None:
        self.hint.setText(text)

    def _set_grid_interval(self, step: float) -> None:
        self.layout.grid_mm = step
        self.canvas.draft.clear()
        self.canvas.refresh_grid()
        self._emit_change("grid")
        if len(self.canvas._grid_sites) < len(self.layout.points):
            self._show_hint("现有灯位坐标已保留，可按 K 将选中灯珠对齐新网格。")

    def _set_pointer_position(self, x: float, y: float) -> None:
        self.position_label.setText(f"X {x:g} mm  Y {y:g} mm")

    def _update_status(self) -> None:
        count = len(self.canvas.selection)
        self.count_label.setText(f"{len(self.layout.points):,} 颗灯位" + (f" · 已选 {count:,}" if count else ""))

    def _emit_change(self, kind="layout", affected=None) -> None:
        self._update_status()
        self._show_mode_hint()
        if kind in ("layout", "wiring", "all"):
            self.refresh_port_status()
        self.changed.emit(kind, affected)

    def refresh_port_status(self) -> None:
        routes = port_points(self.layout)
        scroll = self.port_tree.verticalScrollBar()
        position = scroll.value()
        active = None
        self.port_tree.clear()
        for device_row, player in enumerate(self.layout.players):
            title = f"{player.number} · {player.name}"
            device = QTreeWidgetItem(self.port_tree, [title])
            device.setFlags(device.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            device.setData(0, _DEVICE_CONFIRMED, player.confirmed)
            device.setToolTip(0, f"{title}{' · 待确认' if not player.confirmed else ''}")
            for port, config in enumerate(player.ports, 1):
                key = player.number.casefold(), port
                points = routes.get(key, ())
                maximum = max((p.index for p in points), default=0)
                usage = QTreeWidgetItem(device, [f"DATA{port}", str(len(points)), str(config.pixel_count)])
                usage.setData(0, _PORT_KEY, key)
                usage.setData(0, _PORT_MAX_ADDRESS, maximum)
                usage.setData(0, _PORT_COLOR, output_color(device_row, port))
                usage.setToolTip(0, f"最大已分配地址 {maximum}")
                if self.canvas.highlight_port == (player.number, str(port)):
                    active = usage
        self.port_tree.expandAll()
        if active is not None:
            self.port_tree.setCurrentItem(active)
        else:
            self.canvas.highlight_port = None
        scroll.setValue(position)
        issues = hardware_wiring_issues(self.layout)
        set_tone(self.wiring_status, "error" if issues else "success")
        self.wiring_status.setIcon(tool_icon("diagnostics" if issues else "finish", accent=not issues))
        self.wiring_status.setText(f"接线检查 · {len(issues)}" if issues else "接线正常")
        self.port_hint.setText("点击端口可高亮灯珠并查看走线方向。" if self.layout.players else "可在「播放器设置」添加设备。")

    def _port_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if key := item.data(0, _PORT_KEY):
            current = self.canvas.highlight_port
            if current is not None and (current[0].casefold(), int(current[1])) == tuple(key):
                self.canvas.highlight_port = None
                self.port_tree.clearSelection()
                self.canvas.select(())
                return
        self._locate_port(item, column)

    def _locate_port(self, item: QTreeWidgetItem, _column: int) -> None:
        key = item.data(0, _PORT_KEY)
        if key:
            number, port = key
            player = next((player for player in self.layout.players if player.number.casefold() == number), None)
            self.canvas.highlight_port = (player.number, str(port)) if player is not None else None
            points = port_points(self.layout).get((number, port), ())
            self.canvas.select(point.id for point in points)
            if points:
                self.canvas.fit(points)

    def _warn(self, text: str) -> None:
        QMessageBox.warning(self, "布灯", text)

    def _selected(self, *, single: bool = False) -> list[Point]:
        points = [p for p in self.layout.points if p.id in self.canvas.selection]
        if single and len(points) != 1:
            self._warn("请先选择一颗灯位。")
            return []
        if not points:
            self._warn("请先选择要操作的灯位。")
        return points

    def _new_name(self, base: str) -> str:
        used = {point.group for point in self.layout.points}
        number = 1
        while f"{base} {number}" in used:
            number += 1
        return f"{base} {number}"

    def _insert_fixture(self, fixture: Fixture, points: list[Point]) -> None:
        try:
            validate_grid_points(points, self.layout.points, self.layout.grid_mm)
        except ValueError as exc:
            self._warn(str(exc))
            return
        self.layout.fixtures.append(fixture)
        self.layout.points.extend(points)
        self.canvas.set_colors(None)
        self.canvas.refresh_geometry()
        self._set_mode("select")
        self.canvas.select(p.id for p in points)
        self.canvas.fit()
        self._emit_change()

    def _grid_fixture(self, kind: str) -> None:
        title = "灯带块" if kind == "block" else "灯带屏"
        dialog, form = _form(self, f"添加{title}")
        name = QLineEdit(self._new_name(title))
        side = 8 if kind == "block" else 16
        step = self.layout.grid_mm
        rows, columns = _integer(side), _integer(side)
        dx, dy = _integer(1), _integer(1)
        bounds = _drawing_bounds(self.layout)
        default_origin = snap_to_grid(bounds.right() + step * 2, bounds.top(), step) if self.layout.points else (0, 0)
        x0, y0 = (_real(value) for value in default_origin)
        start = _combo((("左上", "top_left"), ("右上", "top_right"), ("左下", "bottom_left"), ("右下", "bottom_right")))
        direction = _combo((("按行走线", "rows"), ("按列走线", "columns")))
        snake = QCheckBox("相邻行或列反向")
        snake.setChecked(True)
        for label, control in (
            ("分组名称", name), ("每格", QLabel(f"{step:g} mm")), ("行数", rows), ("列数", columns),
            ("列间隔（格）", dx), ("行间隔（格）", dy), ("左上 X（吸附）", x0), ("左上 Y（吸附）", y0),
            ("接线起点", start), ("走线方向", direction), ("蛇形走线", snake),
        ):
            form.addRow(label, control)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            fixture, points = generate_grid(
                rows.value(), columns.value(), dx.value() * step, dy.value() * step, kind=kind,
                origin=snap_to_grid(x0.value(), y0.value(), step), start=start.currentData(), direction=direction.currentData(),
                serpentine=snake.isChecked(), name=name.text().strip() or self._new_name(title),
            )
        except ValueError as exc:
            self._warn(str(exc))
            return
        self._insert_fixture(fixture, points)

    def _draw_fixture(self, mode: str, vertices: list) -> None:
        step = self.layout.grid_mm
        vertices = [snap_to_grid(x, y, step) for x, y in vertices]
        is_strip = mode == "strip"
        minimum = 2 if is_strip else 3
        title = "灯带条" if is_strip else "异形屏"
        if len(set(vertices)) < minimum:
            self._warn(f"{title}需要至少 {minimum} 个不同的顶点。")
            return
        if is_strip:
            try:
                sites = strip_grid_sites(vertices, step)
            except ValueError as exc:
                self._warn(str(exc))
                return
        dialog, form = _form(self, f"添加{title}")
        name = QLineEdit(self._new_name(title))
        form.addRow("分组名称", name)
        form.addRow("轮廓顶点" if not is_strip else "折线顶点", QLabel(str(len(vertices))))
        if is_strip:
            method = _combo((("按灯珠数量", "count"), ("按最小沿线间距", "spacing")))
            quantity = _integer(min(30, len(sites)), maximum=len(sites))
            spacing = _real(step, .001)
            spacing.setEnabled(False)
            method.currentIndexChanged.connect(lambda index: (quantity.setEnabled(index == 0), spacing.setEnabled(index == 1)))
            form.addRow("生成方式", method)
            form.addRow(f"灯珠数量（{len(sites):,} 个交点）", quantity)
            form.addRow("灯珠间距", spacing)
        else:
            dx, dy = _integer(1), _integer(1)
            form.addRow("每格", QLabel(f"{step:g} mm"))
            form.addRow("列间隔（格）", dx)
            form.addRow("行间隔（格）", dy)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name_value = name.text().strip() or self._new_name(title)
        try:
            if is_strip:
                arguments = {"count": quantity.value()} if method.currentIndex() == 0 else {"spacing": spacing.value()}
                fixture, points = generate_grid_strip(vertices, sites, step, name=name_value, **arguments)
            else:
                fixture, points = generate_polygon(vertices, dx.value() * step, dy.value() * step, name=name_value)
        except ValueError as exc:
            self._warn(str(exc))
            return
        self._insert_fixture(fixture, points)

    def _import_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入灯位表", "", "CSV 灯位表 (*.csv)")
        if not path:
            return
        try:
            points = read_points_csv(path)
            validate_grid_points(points, self.layout.points, self.layout.grid_mm)
        except (OSError, ValueError) as exc:
            self._warn(str(exc))
            return
        self.layout.points.extend(points)
        self.canvas.set_colors(None)
        self.canvas.refresh_geometry()
        self.canvas.select(p.id for p in points)
        self.canvas.fit()
        self._emit_change()

    def _select_group(self) -> None:
        groups = sorted({point.group for point in self.layout.points})
        if not groups:
            self._warn("当前工程没有灯位。")
            return
        dialog, form = _form(self, "按分组选择")
        field = _combo((name or "（未分组）", name) for name in groups)
        form.addRow("分组", field)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.canvas.select(p.id for p in self.layout.points if p.group == field.currentData())

    def _set_group(self) -> None:
        points = self._selected()
        if not points:
            return
        dialog, form = _form(self, "设置分组")
        group = QLineEdit(points[0].group)
        form.addRow("分组名称", group)
        group.selectAll()
        group.setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            for point in points:
                point.group = group.text().strip()
            self.canvas.update()
            self._emit_change("groups", points)

    def _set_coordinates(self) -> None:
        points = self._selected(single=True)
        if not points:
            return
        point = points[0]
        dialog, form = _form(self, "设置灯位坐标")
        x, y = _real(point.x_mm), _real(point.y_mm)
        form.addRow("X（吸附）", x)
        form.addRow("Y（吸附）", y)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            step = self.layout.grid_mm
            x0, y0 = snap_to_grid(x.value(), y.value(), step)
            try:
                changed = move_grid_points(self.layout, [point], (x0 - point.x_mm, y0 - point.y_mm))
            except ValueError as exc:
                self._warn(str(exc))
                return
            if changed:
                self.canvas.refresh_coordinates()
                self._emit_change("geometry", [point])

    def _assign_port(self) -> None:
        points = self._selected()
        if not points:
            return
        if not self.layout.players:
            self._warn("请先在「播放器设置」添加设备并配置端口容量。")
            return
        remaining = [p for p in self.layout.points if p.id not in self.canvas.selection]
        self._assign_hardware_port(points, remaining)

    def _assign_hardware_port(self, points: list[Point], remaining: list[Point]) -> None:
        dialog, form = _form(self, f"给 {len(points):,} 颗灯珠分配物理地址")
        controller = _combo((f"{p.number} · {p.name}", p.number) for p in self.layout.players)
        port = _combo((f"DATA{i}", i) for i in range(1, PORT_COUNT + 1))
        start = _integer(1, maximum=MAX_PORT_PIXELS)
        current_controller, current_port = hardware_address(points[0])
        player_index = next((i for i, p in enumerate(self.layout.players) if p.number.casefold() == current_controller), 0)
        controller.setCurrentIndex(player_index)
        port.setCurrentIndex((current_port or 1) - 1)
        routes = defaultdict(set)
        for point in remaining:
            if point.index > 0:
                routes[hardware_address(point)].add(point.index)

        def suggest() -> None:
            player = self.layout.players[controller.currentIndex()]
            for i, config in enumerate(player.ports):
                capacity = f"{config.pixel_count} 颗" if config.pixel_count else "停用"
                port.setItemText(i, f"DATA{i + 1} · {capacity}")
            start.setValue(first_available_address(routes[player.number.casefold(), port.currentData()], len(points)))

        controller.currentIndexChanged.connect(suggest)
        port.currentIndexChanged.connect(suggest)
        suggest()
        form.addRow("播放器", controller)
        form.addRow("输出", port)
        form.addRow("起始地址", start)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        player = self.layout.players[controller.currentIndex()]
        data = port.currentData()
        key = player.number.casefold(), data
        count = player.ports[data - 1].pixel_count
        addresses = range(start.value(), start.value() + len(points))
        if not count or addresses.stop - 1 > count:
            self._warn(f"DATA{data} 的配置容量为 {count} 颗，请调整灯位数量或起始地址。")
            return
        if any(address in routes[key] for address in addresses):
            self._warn("该范围与已分配的物理地址重叠。")
            return
        if all(hardware_address(point) == key and point.index > 0 for point in points):
            points.sort(key=lambda point: point.index)
        self._apply_addresses(points, (player.number, str(data)), addresses)

    def _apply_addresses(self, points: list[Point], key: tuple[str, str], addresses: range) -> None:
        for point, number in zip(points, addresses):
            point.controller, point.port = key
            point.index = number
        self.canvas.refresh_geometry()
        self._emit_change("wiring", points)

    def _renumber(self, *, reverse: bool = False) -> None:
        points = self._selected()
        if not points:
            return
        players = {p.number.casefold(): p.number for p in self.layout.players}
        targets = {_drawing_port(p, players) for p in points if p.controller.strip() and p.port.strip()}
        if not targets:
            self._warn("请先为选中灯位分配端口。")
            return
        for key, route in _ports(self.layout.points, self.layout.players).items():
            if key in targets:
                renumber_route(route, reverse=reverse)
        self.canvas.refresh_geometry()
        self._emit_change("wiring")

    def show_wiring_diagnostics(self, issues: list[WiringIssue] | None = None) -> None:
        if issues is None:
            issues = hardware_wiring_issues(self.layout)
        if not issues:
            QMessageBox.information(self, "接线检查", "灯位接线编号检查通过。")
            return
        dialog = FramelessDialog(self)
        dialog.setWindowTitle("接线检查")
        dialog.resize(490, 280)
        content = QWidget()
        pane = QVBoxLayout(content)
        entries = QListWidget()
        for issue in issues:
            entries.addItem(issue.message)
        entries.setCurrentRow(0)
        pane.addWidget(entries)
        locate = QPushButton("定位灯位")
        pane.addWidget(locate, alignment=Qt.AlignmentFlag.AlignRight)

        def show_issue() -> None:
            index = entries.currentRow()
            if index < 0:
                return
            self.canvas.select(issues[index].point_ids)
            points = [p for p in self.layout.points if p.id in self.canvas.selection]
            if points:
                self.canvas.fit(points)
            dialog.accept()

        locate.clicked.connect(show_issue)
        entries.itemDoubleClicked.connect(show_issue)
        dialog.set_client_widget(content)
        dialog.exec()


def _page_origin(painter: QPainter, printer: QPrinter) -> None:
    area = printer.pageLayout().paintRectPixels(printer.resolution())
    scale = min(area.width() / 1050, area.height() / 740)
    painter.translate((area.width() - scale * 1050) / 2, 0)
    painter.scale(scale, scale)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)


def _page_heading(painter: QPainter, title: str, summary: str) -> None:
    painter.setPen(QColor("#273842"))
    _font(painter, 24, bold=True)
    painter.drawText(QPointF(36, 40), title)
    _font(painter, 13)
    painter.drawText(QPointF(36, 65), summary)
    painter.setPen(QPen(QColor("#c5cfd4"), 1))
    painter.drawLine(QLineF(36, 78, 1014, 78))


def _print_plan(painter: QPainter, printer: QPrinter, layout: Layout, ports: dict, port=None) -> None:
    painter.save()
    _page_origin(painter, printer)
    points = ports.get(port, []) if port is not None else None
    bounds = _drawing_bounds(layout, points)
    title = f"端口布灯图 · {_title(port)}" if port is not None else "施工接线总图"
    size = len(layout.points) if points is None else len(points)
    _page_heading(painter, title, f"{size:,} 颗灯珠    {bounds.width():g} × {bounds.height():g} mm")
    mid = bounds.center()
    ratio = min(840 / max(bounds.width(), 1), 500 / max(bounds.height(), 1), 600)

    def project(x: float, y: float) -> QPointF:
        return QPointF(525 + (x - mid.x()) * ratio, 405 + (y - mid.y()) * ratio)

    _paint_wiring(painter, layout, ports, project, port, dark=False, point_numbers=port is not None)
    _font(painter, 11)
    legend = list(ports) if port is None else [port]
    for index, key in enumerate(legend[:9]):
        color = _port_color(list(ports).index(key), dark=False)
        x = 42 + index % 3 * 330
        y = 685 + index // 3 * 17
        painter.setPen(QPen(color, 2))
        painter.drawLine(QLineF(x, y - 3, x + 17, y - 3))
        painter.setPen(QColor("#26313c"))
        painter.drawText(QRectF(x + 24, y - 15, 290, 17), Qt.AlignmentFlag.AlignVCenter,
                         f"{_title(key)}    {len(ports[key]):,} 颗")
    if len(legend) > 9:
        painter.drawText(QPointF(42, 734), f"共 {len(legend)} 个端口，完整编号见端口明细。")
    painter.restore()


DETAIL_PAGE_SIZE = 80


def _print_detail_table(painter: QPainter, printer: QPrinter, port: tuple[str, str],
                        points: list[Point], start: int) -> None:
    painter.save()
    _page_origin(painter, printer)
    subset = points[start:start + DETAIL_PAGE_SIZE]
    if not subset:
        painter.restore()
        return
    _page_heading(painter, f"端口灯位明细 · {_title(port)}",
                  f"第 {start + 1:,}–{start + len(subset):,} 条，共 {len(points):,} 条    坐标单位 mm")
    for column in range(2):
        x = 36 + column * 494
        y = 94
        pane_width, row_height = 480, 15
        widths = (65, 107, 107, 201)
        painter.fillRect(QRectF(x, y, pane_width, 24), QColor("#e9eff0"))
        painter.setPen(QColor("#26313c"))
        _font(painter, 12, bold=True)
        for offset, (title, width) in enumerate(zip(("序号", "X", "Y", "分组"), widths)):
            painter.drawText(QRectF(x + sum(widths[:offset]) + 6, y, width - 10, 24),
                             Qt.AlignmentFlag.AlignVCenter, title)
        _font(painter, 11)
        for index, point in enumerate(subset[column * 40:(column + 1) * 40]):
            top = y + 24 + index * row_height
            if index % 2:
                painter.fillRect(QRectF(x, top, pane_width, row_height), QColor("#f4f6f7"))
            for offset, (value, width) in enumerate(zip((str(point.index or "—"), f"{point.x_mm:g}",
                                                          f"{point.y_mm:g}", point.group or "—"), widths)):
                field = painter.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, width - 12)
                painter.drawText(QRectF(x + sum(widths[:offset]) + 6, top, width - 10, row_height),
                                 Qt.AlignmentFlag.AlignVCenter, field)
    painter.restore()


def print_layout(printer: QPrinter, layout: Layout, *, details: bool = False,
                 port_filter: tuple[str, str] | None = None) -> None:
    """Paint a construction overview or selected port diagrams with paged LED tables."""
    if not layout.points:
        raise ValueError("当前布灯图没有灯位。")
    ports = _ports(layout.points, layout.players)
    painter = QPainter()
    if not painter.begin(printer):
        raise OSError("无法打开打印设备。")
    try:
        if not details:
            _print_plan(painter, printer, layout, ports)
            return
        first = True
        selected = [port_filter] if port_filter is not None else list(ports)
        for port in selected:
            points = ports[port]
            if not first and not printer.newPage():
                raise OSError("打印机无法开始下一页。")
            first = False
            _print_plan(painter, printer, layout, ports, port)
            for start in range(0, len(points), DETAIL_PAGE_SIZE):
                if not printer.newPage():
                    raise OSError("打印机无法开始下一页。")
                _print_detail_table(painter, printer, port, points, start)
    finally:
        painter.end()


class LayoutViewer(FramelessDialog):
    def __init__(self, layout: Layout, parent: QWidget | None = None):
        super().__init__(parent)
        layout = deepcopy(layout)
        self.layout = layout
        self.setWindowTitle("施工接线图")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(990, 685)
        self.canvas = LayoutCanvas(layout, self, read_only=True)
        self.canvas.construction = True
        ports = _ports(layout.points, layout.players)
        self.filter = _combo([("所有端口", None)] + [(f"{_title(key)}（{len(points):,} 颗）", key)
                                                      for key, points in ports.items()])
        self.filter.currentIndexChanged.connect(self._filter)
        fit = QPushButton("适应画布")
        fit.clicked.connect(lambda: self.canvas.fit())
        overview = QPushButton("打印总图")
        overview.clicked.connect(lambda: self._print(details=False))
        details = QPushButton("打印端口明细")
        details.clicked.connect(lambda: self._print(details=True))
        overview.setEnabled(bool(layout.points))
        details.setEnabled(bool(layout.points))
        tools = QHBoxLayout()
        tools.addWidget(QLabel("端口"))
        tools.addWidget(self.filter)
        tools.addWidget(fit)
        tools.addStretch()
        tools.addWidget(overview)
        tools.addWidget(details)
        self.summary = QLabel()
        content = QWidget()
        panel = QVBoxLayout(content)
        panel.addLayout(tools)
        panel.addWidget(self.canvas, 1)
        panel.addWidget(self.summary)
        self.set_client_widget(content)
        self._filter()

    def _filter(self) -> None:
        port = self.filter.currentData()
        self.canvas.port_filter = tuple(port) if port is not None else None
        points = self.canvas._active_points()
        bounds = _drawing_bounds(self.layout, points)
        active = self.layout.points if points is None else points
        keys = _ports(active, self.layout.players)
        groups = {point.group for point in active if point.group}
        size = f" · {bounds.width():g} × {bounds.height():g} mm" if active else ""
        self.summary.setText(f"{len(active):,} 颗灯珠 · {len(keys)} 个端口 · {len(groups)} 个分组{size}")
        self.canvas.fit()

    def _print(self, *, details: bool) -> None:
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setPageOrientation(QPageLayout.Orientation.Landscape)
        printer.setDocName("光序 LUXFLOW · 端口明细" if details else "光序 LUXFLOW · 施工接线总图")
        dialog = QPrintDialog(printer, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                print_layout(printer, self.layout, details=details, port_filter=self.canvas.port_filter)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "打印施工图", str(exc))


def open_layout_viewer(layout: Layout, parent: QWidget | None = None) -> LayoutViewer:
    dialog = LayoutViewer(layout, parent)
    dialog.show()
    return dialog
