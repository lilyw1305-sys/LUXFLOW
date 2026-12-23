"""Group-based program timeline and direct clip editing."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from heapq import heappop, heappush
from math import ceil

from PySide6.QtCore import QEvent, QPointF, QRectF, QSizeF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QContextMenuEvent, QFont, QKeySequence, QPainter, QPainterPath, QPen, QPolygonF,
)
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QMenu, QToolTip, QWidget

from .hardware import group_label
from .layout_icons import GROUP_COLORS
from .models import MAX_TRACKS, Clip, Program, frame_time_ms


def time_label(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{millis:03}"


def overlapping_clips(program: Program, clip_id: str | None, groups: list[str], start: int,
                      duration: int, *, layer: int | None = None) -> set[tuple[str, str | None]]:
    targets = set(groups or [None])
    return {
        (other.id, group) for other in program.clips
        if other.id != clip_id and other.start_ms < start + duration and other.end_in(program.duration_ms) > start
        and (layer is None or other.track == layer)
        for group in targets.intersection(other.target_groups or [None])
    }


def occupied_layers(program: Program, groups: list[str], start: int, duration: int) -> set[int]:
    overlaps = overlapping_clips(program, None, groups, start, duration)
    ids = {clip_id for clip_id, _ in overlaps}
    return {clip.track for clip in program.clips if clip.id in ids}


def overlay_layer(layers: set[int], base: int = 0) -> int:
    layer = max(layers | {base}) + 1
    if layer >= MAX_TRACKS:
        raise ValueError(f"此时段没有可用的上层（最多 {MAX_TRACKS} 层）。")
    return layer


@dataclass(frozen=True)
class Lane:
    group: str | None
    available: bool

    @property
    def title(self) -> str:
        if self.group is None:
            return "全部灯位（旧片段）"
        label = group_label(self.group)
        return label if self.available else f"{label} · 缺失"


@dataclass(frozen=True)
class PositionedClip:
    clip: Clip
    band: int


@dataclass
class ClipDrag:
    clip: Clip
    original_row: int
    row: int
    edge: str
    origin_x: float
    start_ms: int
    duration_ms: int
    source_in_ms: int


@dataclass
class BatchDrag:
    clip: Clip
    row: int
    origin: QPointF
    active: bool = False
    lane_delta: int = 0
    time_delta_ms: int = 0


def band_clips(clips: list[Clip], program_duration_ms: int) -> tuple[list[PositionedClip], int]:
    active = []
    free = []
    bands = 0
    positioned = []
    for clip in sorted(clips, key=lambda item: (item.start_ms, item.track)):
        while active and active[0][0] <= clip.start_ms:
            _, band = heappop(active)
            heappush(free, band)
        if free:
            band = heappop(free)
        else:
            band = bands
            bands += 1
        positioned.append(PositionedClip(clip, band))
        heappush(active, (clip.end_in(program_duration_ms), band))
    return positioned, max(1, bands)


class Timeline(QWidget):
    clip_selected = Signal(object)
    selection_changed = Signal(object, object)
    reveal_lane_requested = Signal(int)
    seek_requested = Signal(int)
    clip_start_requested = Signal(object)
    edit_requested = Signal(str, int, int, int, int)
    batch_move_requested = Signal(int, int)
    delete_requested = Signal()
    copy_requested = Signal()
    paste_requested = Signal(int)
    preview_filter_changed = Signal()
    zoom_changed = Signal(int)

    GUTTER = 146
    RULER = 31
    ROW = 55
    BAND = 34
    ZOOM_MIN = 16
    ZOOM_MAX = 240
    DEFAULT_ZOOM = 86

    def __init__(self, parent=None):
        super().__init__(parent)
        self.program: Program | None = None
        self.selected: str | None = None
        self.selected_ids: frozenset[str] = frozenset()
        self.missing_clips: set[str] = set()
        self.lanes: list[Lane] = []
        self.group_counts: dict[str, int] = {}
        self.solo_groups: set[str] = set()
        self.active_lane = -1
        self.position_ms = 0
        self.pixels_per_second = self.DEFAULT_ZOOM
        self.drag: ClipDrag | None = None
        self._batch_drag: BatchDrag | None = None
        self.scrubbing = False
        self._marquee_start: QPointF | None = None
        self._marquee: QRectF | None = None
        self._marquee_additive = False
        self._drag_pointer: QPointF | None = None
        self._drag_scroll = QTimer(self)
        self._drag_scroll.setInterval(25)
        self._drag_scroll.timeout.connect(self._scroll_drag)
        self.clipboard_available = False
        self.preview_only = False
        self._origin = (0, 0)
        self._tops: list[int] = []
        self._heights: list[int] = []
        self._clips_by_lane: list[list[PositionedClip]] = []
        self._clip_rows: dict[str, list[int]] = {}
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(520, 160)

    def set_preview_only(self, previewing: bool) -> None:
        self.preview_only = previewing
        self.scrubbing = False
        self.drag = self._batch_drag = None
        self._marquee_start = self._marquee = None
        self._stop_drag_scroll()
        self.unsetCursor()

    def set_program(self, program: Program, selected: str | None, groups: list[str],
                    missing_clips: set[str] | None = None, *, group_counts: dict[str, int] | None = None):
        previous = self.selected_lane
        same_program = self.program is not None and self.program.id == program.id
        if not same_program:
            self._marquee_start = self._marquee = None
            self._batch_drag = None
            self._stop_drag_scroll()
        self.program = program
        self.missing_clips = missing_clips or set()
        self.group_counts = group_counts or {}
        self.solo_groups.intersection_update(groups)
        lanes = {name: Lane(name, True) for name in groups}
        by_group: dict[str | None, list[Clip]] = {}
        for clip in program.clips:
            for name in dict.fromkeys(clip.target_groups or [None]):
                lanes.setdefault(name, Lane(name, False))
                by_group.setdefault(name, []).append(clip)
        self.lanes = list(lanes.values())

        self._tops.clear()
        self._heights.clear()
        self._clips_by_lane.clear()
        self._clip_rows.clear()
        top = self.RULER
        for row, lane in enumerate(self.lanes):
            positioned, bands = band_clips(by_group.get(lane.group, []), program.duration_ms)
            for item in positioned:
                self._clip_rows.setdefault(item.clip.id, []).append(row)
            height = max(self.ROW, bands * self.BAND + 12)
            self._tops.append(top)
            self._heights.append(height)
            self._clips_by_lane.append(positioned)
            top += height
        preserve = same_program and self.selected == selected
        clip_ids = self.selected_ids.intersection(self._clip_rows) if preserve else None
        self.set_selection(selected if selected in self._clip_rows else None, clip_ids=clip_ids)
        active = next((row for row, lane in enumerate(self.lanes) if previous and lane.group == previous.group), None)
        self.active_lane = (next((row for row, lane in enumerate(self.lanes) if lane.available), -1)
                            if active is None else active)
        self._resize_contents()
        self.update()

    @property
    def selected_lane(self) -> Lane | None:
        return self.lanes[self.active_lane] if 0 <= self.active_lane < len(self.lanes) else None

    def lane_rows(self, clip: Clip) -> list[int]:
        return self._clip_rows.get(clip.id, [])

    def projection_rect(self, clip: Clip, row: int) -> QRectF:
        item = next((item for item in self._clips_by_lane[row] if item.clip.id == clip.id), None)
        if item is None:
            return QRectF()
        return self._positioned_rect(row, item)

    def set_lane(self, row: int):
        if 0 <= row < len(self.lanes) and self.active_lane != row:
            self.active_lane = row
            self.preview_filter_changed.emit()
            self.update()

    def _solo_rect(self, row: int) -> QRectF:
        top, height = self.lane_bounds(row)
        return QRectF(self._origin[0] + self.GUTTER - 60, top + (height - 20) / 2, 22, 20)

    def _toggle_solo(self, row: int) -> bool:
        if not 0 <= row < len(self.lanes) or not self.lanes[row].available:
            return False
        self.solo_groups.symmetric_difference_update((self.lanes[row].group,))
        self.preview_filter_changed.emit()
        self.update()
        return True

    def set_selection(self, clip_id: str | None, *, clip_ids: Iterable[str] | None = None):
        ids = frozenset(clip_ids or ()) | {clip_id} if clip_id is not None else frozenset()
        if clip_id != self.selected or ids != self.selected_ids:
            self.selected = clip_id
            self.selected_ids = ids
            self.update()

    def _apply_selection(self, ids: set[str] | frozenset[str], preferred: str | None = None) -> None:
        primary = preferred if preferred in ids else self.selected
        if primary not in ids:
            primary = next((clip.id for clip in self.program.clips if clip.id in ids), None)
        self.set_selection(primary, clip_ids=ids)
        self.selection_changed.emit(primary, self.selected_ids)

    def set_viewport_origin(self, x: int, y: int):
        self._origin = (x, y)
        self.update()

    def set_zoom(self, pixels_per_second: float):
        if pixels_per_second == self.pixels_per_second:
            return
        self.pixels_per_second = pixels_per_second
        self._resize_contents()
        self.update()

    def _scroll_area(self) -> QAbstractScrollArea | None:
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QAbstractScrollArea):
            parent = parent.parentWidget()
        return parent

    def wheelEvent(self, event):
        if self.program is None or not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().wheelEvent(event)
            return
        event.accept()
        steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 30
        if not steps:
            return
        previous = self.pixels_per_second
        value = round(previous * 1.2 ** max(-8, min(steps, 8)))
        if value == previous:
            value += 1 if steps > 0 else -1
        value = max(self.ZOOM_MIN, min(value, self.ZOOM_MAX))
        if value == previous:
            return
        area = self._scroll_area()
        if area is not None:
            horizontal = area.horizontalScrollBar()
            screen_x = max(self.GUTTER, event.position().x() - horizontal.value())
            anchor_x = horizontal.value() + screen_x - self.GUTTER
        self.set_zoom(value)
        self.zoom_changed.emit(value)
        if area is not None:
            horizontal.setValue(round(anchor_x * value / previous + self.GUTTER - screen_x))

    def _resize_contents(self):
        if self.program is not None:
            bottom = self._tops[-1] + self._heights[-1] if self._tops else self.RULER
            self.setMinimumSize(
                min(16_000_000, max(520, round(self.x_for_time(self.program.duration_ms)) + 30)),
                max(160, bottom),
            )

    def x_for_time(self, ms: int) -> float:
        return self.GUTTER + ms * self.pixels_per_second / 1000

    def set_position(self, ms: int):
        old_x = self.x_for_time(self.position_ms)
        new_x = self.x_for_time(ms)
        self.position_ms = ms
        for x in (old_x, new_x):
            self.update(round(x) - 7, 0, 15, self.height())

    def lane_bounds(self, row: int) -> tuple[int, int]:
        return self._tops[row], self._heights[row]

    def _row_at(self, y: float) -> int:
        row = bisect_right(self._tops, y) - 1
        if row >= 0 and y < self._tops[row] + self._heights[row]:
            return row
        return -1

    def _time_at(self, x: float) -> int:
        return round((x - self.GUTTER) * 1000 / self.pixels_per_second)

    def _clip_rect(self, row: int, start_ms: int, duration_ms: int, *, band=0) -> QRectF:
        top, height = self.lane_bounds(row)
        inset = 6 if height > self.ROW else (height - self.BAND) / 2
        return QRectF(
            self.x_for_time(start_ms), top + inset + band * self.BAND + 2,
            max(4, duration_ms * self.pixels_per_second / 1000), self.BAND - 4,
        )

    def _positioned_rect(self, row: int, item: PositionedClip) -> QRectF:
        clip = item.clip
        return self._clip_rect(row, clip.start_ms, clip.duration_in(self.program.duration_ms), band=item.band)

    def _hit(self, pos: QPointF) -> PositionedClip | None:
        x, y = self._origin
        row = self._row_at(pos.y())
        if row < 0 or pos.x() < x + self.GUTTER or pos.y() < y + self.RULER:
            return None
        for item in reversed(self._clips_by_lane[row]):
            if self._positioned_rect(row, item).contains(pos):
                return item
        return None

    def _snap(self, ms: int) -> int:
        fps = self.program.fps
        return frame_time_ms(round(ms * fps / 1000), fps)

    def _seek(self, x: float):
        self.seek_requested.emit(min(max(0, self._time_at(x)), self.program.duration_ms - 1))

    def _marquee_rect(self, start: QPointF, end: QPointF) -> QRectF | None:
        if self._marquee is None and (end - start).manhattanLength() < QApplication.startDragDistance():
            return None
        body = QRectF(QPointF(self.GUTTER, self.RULER), QPointF(self.width(), self.height()))
        area = QRectF(start, self._visible_body_end(end)).normalized()
        area.setSize(QSizeF(max(1.0, area.width()), max(1.0, area.height())))
        return area.intersected(body)

    def _visible_body_end(self, pos: QPointF) -> QPointF:
        left, top = self._origin
        return QPointF(min(self.width(), max(left + self.GUTTER, pos.x())),
                       min(self.height(), max(top + self.RULER, pos.y())))

    def _marquee_clips(self, rect: QRectF) -> set[str]:
        first = max(0, bisect_right(self._tops, rect.top()) - 1)
        last = bisect_right(self._tops, rect.bottom())
        return {item.clip.id for row in range(first, last) for item in self._clips_by_lane[row]
                if rect.intersects(self._positioned_rect(row, item))}

    def _finish_marquee(self, end: QPointF) -> None:
        start, self._marquee_start = self._marquee_start, None
        rect = self._marquee_rect(start, end)
        self._marquee = None
        if rect is None:
            if not self._marquee_additive:
                self.clip_selected.emit(None)
                self._seek(start.x())
        else:
            ids = self._marquee_clips(rect)
            if self._marquee_additive:
                ids.update(self.selected_ids)
            self._apply_selection(ids)
        self.update()

    def _update_batch_drag(self, pos: QPointF) -> None:
        drag = self._batch_drag
        if not drag.active and (pos - drag.origin).manhattanLength() < QApplication.startDragDistance():
            return
        if not drag.active:
            drag.active = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        pos = self._visible_body_end(pos)
        last_y = self._tops[-1] + self._heights[-1] - 1
        drag.lane_delta = self._row_at(min(pos.y(), last_y)) - drag.row
        delta_ms = round((pos.x() - drag.origin.x()) * 1000 / self.pixels_per_second)
        drag.time_delta_ms = self._snap(drag.clip.start_ms + delta_ms) - drag.clip.start_ms if delta_ms else 0

    @staticmethod
    def _edge_step(value: float, start: int, end: int) -> int:
        margin = min(30, (end - start) // 4)
        if margin <= 0:
            return 0
        if value < start + margin:
            return -min(40, ceil(start + margin - value))
        if value > end - margin:
            return min(40, ceil(value - (end - margin)))
        return 0

    def _scroll_drag(self) -> None:
        area = self._scroll_area()
        if self._drag_pointer is None or area is None:
            self._stop_drag_scroll()
            return
        viewport = area.viewport()
        dx = self._edge_step(self._drag_pointer.x(), self.GUTTER, viewport.width())
        dy = self._edge_step(self._drag_pointer.y(), self.RULER, viewport.height())
        horizontal, vertical = area.horizontalScrollBar(), area.verticalScrollBar()
        old = horizontal.value(), vertical.value()
        horizontal.setValue(old[0] + dx)
        vertical.setValue(old[1] + dy)
        if old == (horizontal.value(), vertical.value()):
            self._drag_scroll.stop()
            return
        pos = self.mapFrom(viewport, self._drag_pointer)
        if self._marquee_start is not None:
            self._marquee = self._marquee_rect(self._marquee_start, pos)
        elif self._batch_drag is not None:
            self._update_batch_drag(pos)
        self.update()

    def _track_drag_scroll(self, pos: QPointF) -> None:
        area = self._scroll_area()
        if area is not None:
            self._drag_pointer = self.mapTo(area.viewport(), pos)
            if not self._drag_scroll.isActive():
                self._drag_scroll.start()

    def _stop_drag_scroll(self) -> None:
        self._drag_scroll.stop()
        self._drag_pointer = None

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.program is None:
            return super().mousePressEvent(event)
        self.setFocus()
        pos = event.position()
        x, y = self._origin
        if self.preview_only:
            if pos.x() >= x + self.GUTTER:
                self.scrubbing = True
                self._seek(pos.x())
            return
        row = self._row_at(pos.y()) if pos.y() >= y + self.RULER else -1
        if row >= 0 and self._solo_rect(row).contains(pos) and self._toggle_solo(row):
            return
        modifiers = event.modifiers()
        additive = bool(modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
        self.set_lane(row)
        if pos.x() < x + self.GUTTER:
            if row >= 0 and not additive:
                self.clip_selected.emit(None)
            return
        item = self._hit(pos)
        if item is None:
            if pos.y() >= y + self.RULER:
                self._marquee_start = pos
                self._marquee_additive = additive
            else:
                self.clip_selected.emit(None)
                self.scrubbing = True
                self._seek(pos.x())
            return
        clip = item.clip
        if additive:
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                ids = self.selected_ids.symmetric_difference((clip.id,))
            else:
                ids = self.selected_ids | {clip.id}
            self._apply_selection(ids, preferred=clip.id)
            return
        if clip.id in self.selected_ids and len(self.selected_ids) > 1:
            self._batch_drag = BatchDrag(clip, row, pos)
            return
        self.clip_selected.emit(clip.id)
        rect = self._positioned_rect(row, item)
        edge = self._edge(rect, pos.x())
        duration = clip.duration_in(self.program.duration_ms)
        self.drag = ClipDrag(clip, row, row, edge, pos.x(), clip.start_ms, duration, clip.source_in_ms)
        self.setCursor(Qt.CursorShape.ClosedHandCursor if edge == "move" else Qt.CursorShape.SizeHorCursor)

    @staticmethod
    def _edge(rect: QRectF, x: float) -> str:
        handle = min(7, rect.width() / 4)
        if x - rect.left() <= handle:
            return "left"
        if rect.right() - x <= handle:
            return "right"
        return "move"

    def mouseMoveEvent(self, event):
        if self.program is None:
            return
        pos = event.position()
        if self.scrubbing:
            self._seek(pos.x())
            return
        if self.preview_only:
            return
        if self._marquee_start is not None:
            self._marquee = self._marquee_rect(self._marquee_start, pos)
            if self._marquee is not None:
                self._track_drag_scroll(pos)
            self.update()
            return
        if self._batch_drag is not None:
            self._update_batch_drag(pos)
            if self._batch_drag.active:
                self._track_drag_scroll(pos)
            self.update()
            return
        if self.drag is None:
            item = self._hit(pos)
            if item is None:
                row = self._row_at(pos.y()) if pos.y() >= self._origin[1] + self.RULER else -1
                if row >= 0 and self.lanes[row].available and self._solo_rect(row).contains(pos):
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    self.unsetCursor()
            else:
                rect = self._positioned_rect(self._row_at(pos.y()), item)
                self.setCursor(Qt.CursorShape.OpenHandCursor if self._edge(rect, pos.x()) == "move" else Qt.CursorShape.SizeHorCursor)
            return
        drag = self.drag
        clip = drag.clip
        delta = round((pos.x() - drag.origin_x) * 1000 / self.pixels_per_second)
        program_end = self.program.duration_ms
        end = clip.end_in(program_end)
        duration = end - clip.start_ms
        minimum = min(duration, ceil(1000 / self.program.fps))
        if drag.edge == "move":
            row = self._row_at(pos.y())
            drag.row = drag.original_row
            if len(clip.target_groups) == 1 and row >= 0 and self.lanes[row].available:
                drag.row = row
            start = self._snap(clip.start_ms + delta) if delta else clip.start_ms
            drag.start_ms = min(max(0, start), program_end - (minimum if clip.until_end else duration))
            if clip.until_end:
                drag.duration_ms = program_end - drag.start_ms
        elif drag.edge == "left":
            earliest = max(0, clip.start_ms - clip.source_in_ms) if clip.kind == "video" else 0
            start = self._snap(clip.start_ms + delta) if delta else clip.start_ms
            drag.start_ms = min(max(earliest, start), end - minimum)
            drag.duration_ms = end - drag.start_ms
            if clip.kind == "video":
                drag.source_in_ms = clip.source_in_ms + drag.start_ms - clip.start_ms
        else:
            if delta and (delta < 0 or not clip.until_end):
                end = self._snap(end + delta)
            drag.duration_ms = min(max(clip.start_ms + minimum, end), program_end) - clip.start_ms
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        self._stop_drag_scroll()
        if self._marquee_start is not None:
            self._finish_marquee(event.position())
            return
        if self._batch_drag is not None:
            self._update_batch_drag(event.position())
            batch, self._batch_drag = self._batch_drag, None
            if batch.active:
                if batch.lane_delta or batch.time_delta_ms:
                    self.batch_move_requested.emit(batch.lane_delta, batch.time_delta_ms)
            else:
                self.clip_selected.emit(batch.clip.id)
            self.unsetCursor()
            self.update()
            return
        self.scrubbing = False
        drag, self.drag = self.drag, None
        if drag is not None:
            clip = drag.clip
            before = (drag.original_row, clip.start_ms, clip.duration_in(self.program.duration_ms), clip.source_in_ms)
            after = (drag.row, drag.start_ms, drag.duration_ms, drag.source_in_ms)
            if before != after:
                self.edit_requested.emit(clip.id, *after)
            self.unsetCursor()
            self.update()

    def keyPressEvent(self, event):
        if self.preview_only:
            return super().keyPressEvent(event)
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_requested.emit()
            return
        if self.program is not None and event.matches(QKeySequence.StandardKey.Paste):
            if not event.isAutoRepeat():
                self.paste_requested.emit(self._snap(self.position_ms))
            return
        if self.program is not None and event.matches(QKeySequence.StandardKey.SelectAll):
            self._apply_selection(set(self._clip_rows))
            return
        key = event.key()
        if key == Qt.Key.Key_Escape and (self.selected_ids or self._marquee_start is not None or self._batch_drag is not None):
            self._marquee_start = self._marquee = None
            self._stop_drag_scroll()
            if self._batch_drag is None:
                self.clip_selected.emit(None)
            else:
                self._batch_drag = None
                self.unsetCursor()
            self.update()
            return
        if key == Qt.Key.Key_S and event.modifiers() == Qt.KeyboardModifier.NoModifier and self._toggle_solo(self.active_lane):
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected:
            self.delete_requested.emit()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.lanes:
            row = max(0, min(len(self.lanes) - 1, self.active_lane + (1 if key == Qt.Key.Key_Down else -1)))
            self.set_lane(row)
            self.reveal_lane_requested.emit(row)
            self.clip_selected.emit(None)
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        if self.program is None or self.preview_only:
            return super().contextMenuEvent(event)
        start = self._snap(self.position_ms)
        copy_id = self.selected
        if event.reason() == QContextMenuEvent.Reason.Mouse:
            pos = QPointF(event.pos())
            left, top = self._origin
            row = self._row_at(pos.y()) if pos.y() >= top + self.RULER else -1
            if row < 0:
                return super().contextMenuEvent(event)
            self.setFocus()
            self.set_lane(row)
            item = self._hit(pos)
            copy_id = item.clip.id if item is not None else None
            if pos.x() >= left + self.GUTTER:
                start = self._time_at(pos.x())
                if 0 <= start < self.program.duration_ms:
                    last_frame = frame_time_ms(self.program.frame_count - 1, self.program.fps)
                    start = min(self._snap(start), last_frame)

        lane = self.selected_lane
        menu = QMenu(self)
        count = len(self.selected_ids) if copy_id in self.selected_ids else 1
        copy_label = f"复制片段（{count} 个）" if count > 1 else "复制片段"
        copy_action = menu.addAction(f"{copy_label}\tCtrl+C")
        copy_action.setEnabled(copy_id is not None)
        locate_action = menu.addAction("定位到片段起点")
        locate_action.setEnabled(copy_id is not None)
        paste_action = menu.addAction("粘贴到此轨道\tCtrl+V")
        paste_action.setEnabled(self.clipboard_available and lane is not None and lane.available
                                and 0 <= start < self.program.duration_ms)
        menu.addSeparator()
        delete_label = f"删除片段（{count} 个）" if count > 1 else "删除片段"
        delete_action = menu.addAction(f"{delete_label}\tDelete")
        delete_action.setEnabled(copy_id is not None)
        action = menu.exec(event.globalPos())
        menu.deleteLater()
        if action in (copy_action, delete_action):
            if copy_id not in self.selected_ids:
                self.clip_selected.emit(copy_id)
            if action == copy_action:
                self.copy_requested.emit()
            else:
                self.delete_requested.emit()
        elif action == locate_action:
            clip = next((clip for clip in self.program.clips if clip.id == copy_id), None)
            if clip is not None:
                self.clip_start_requested.emit(clip)
        elif action == paste_action:
            self.paste_requested.emit(start)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            row = self._row_at(pos.y())
            if row >= 0 and pos.y() >= self._origin[1] + self.RULER:
                text = None
                if pos.x() < self._origin[0] + self.GUTTER:
                    lane = self.lanes[row]
                    if lane.available and self._solo_rect(row).contains(QPointF(pos)):
                        text = "取消隔离此分组 [S]" if lane.group in self.solo_groups else "隔离预览此分组 [S]"
                    else:
                        text = lane.title
                        if lane.available and self.clipboard_available:
                            text += " · 粘贴 [Ctrl+V]"
                elif item := self._hit(QPointF(pos)):
                    text = f"{self._clip_title(item.clip)} · Ctrl+单击多选 · Ctrl+滚轮缩放"
                else:
                    text = "拖动空白处框选 · Ctrl+A 全选 · Ctrl+滚轮缩放"
                if text:
                    QToolTip.showText(event.globalPos(), text, self)
                    return True
        return super().event(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        exposed = event.rect()
        painter.fillRect(exposed, QColor("#10141a"))
        if self.program is None:
            return
        left, top = self._origin
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12)
        painter.setFont(font)
        first = max(0, bisect_right(self._tops, exposed.top()) - 1)
        last = bisect_right(self._tops, exposed.bottom())
        rows = range(first, last)
        for row in rows:
            y, height = self.lane_bounds(row)
            painter.fillRect(exposed.left(), y, exposed.width(), height, QColor("#171e28" if row % 2 else "#111820"))
            painter.setPen(QColor("#293442"))
            painter.drawLine(exposed.left(), y, exposed.right(), y)

        ruler = QRectF(exposed.left(), top, exposed.width(), self.RULER)
        painter.fillRect(ruler, QColor("#171e28"))
        self._paint_grid(painter, exposed)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.setClipRect(QRectF(left + self.GUTTER, top + self.RULER, max(0, self.width() - left - self.GUTTER),
                                   max(0, self.height() - top - self.RULER)))
        highlight = self.selected_ids
        if self._marquee is not None:
            highlight = self._marquee_clips(self._marquee)
            if self._marquee_additive:
                highlight.update(self.selected_ids)
        handles = self._marquee is None and len(highlight) == 1
        batch = self._batch_drag if self._batch_drag is not None and self._batch_drag.active else None
        for row in rows:
            for item in self._clips_by_lane[row]:
                clip = item.clip
                if self.drag is not None and self.drag.clip.id == clip.id:
                    continue
                rect = self._positioned_rect(row, item)
                if rect.intersects(QRectF(exposed)):
                    selected = clip.id in highlight
                    if batch is not None and selected:
                        painter.setOpacity(0.35)
                    self._draw_clip(painter, clip, rect, row, selected, handles=handles)
                    if batch is not None and selected:
                        painter.setOpacity(1)
        if self._marquee is not None:
            painter.fillRect(self._marquee, QColor(89, 217, 185, 46))
            painter.setPen(QPen(QColor("#aef6da"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self._marquee)
        if self.drag is not None:
            self._paint_drag(painter)
        if batch is not None:
            self._paint_batch_drag(painter, batch, rows, QRectF(exposed))
        if not self.lanes:
            painter.setPen(QColor("#8297b3"))
            painter.drawText(QPointF(left + self.GUTTER + 16, top + self.RULER + 29), "在布灯图中添加灯位后即可编排分组")
        painter.restore()

        x = self.x_for_time(self.position_ms)
        if x >= left + self.GUTTER:
            painter.setPen(QPen(QColor("#aef6da"), 1.5))
            painter.drawLine(QPointF(x, top), QPointF(x, self.height()))
            painter.setBrush(QColor("#aef6da"))
            painter.drawPolygon([QPointF(x - 5, top), QPointF(x + 5, top), QPointF(x, top + 9)])
        self._paint_labels(painter, rows)

    def _paint_grid(self, painter: QPainter, exposed):
        left, top = self._origin
        visible_left = max(left + self.GUTTER, exposed.left())
        visible_right = min(self.x_for_time(self.program.duration_ms), exposed.right())
        step = next((tick for tick in (100, 250, 500, 1000, 2000, 5000, 10_000, 30_000, 60_000)
                     if tick * self.pixels_per_second >= 56_000), 60_000)
        first = max(0, self._time_at(visible_left) // step * step)
        painter.save()
        font = QFont("Consolas")
        font.setPixelSize(12)
        painter.setFont(font)
        for ms in range(first, max(first, self._time_at(visible_right)) + 1, step):
            x = round(self.x_for_time(ms))
            painter.setPen(QColor("#22303b"))
            painter.drawLine(x, top + self.RULER - 6, x, self.height())
            painter.setPen(QColor("#9aaabb"))
            label = f"{ms / 1000:g}s" if ms < 60_000 else time_label(ms)[3:8] if ms < 3_600_000 else time_label(ms)[:8]
            painter.drawText(x + 5, top + 19, label)
        painter.restore()

    def _paint_labels(self, painter: QPainter, rows: range):
        left, top = self._origin
        font = painter.font()
        numeric = QFont("Consolas")
        numeric.setPixelSize(12)
        for row in rows:
            y, height = self.lane_bounds(row)
            rect = QRectF(left, y, self.GUTTER, height)
            selected = row == self.active_lane
            painter.fillRect(rect, QColor("#203b36" if selected else "#171e28"))
            painter.setPen(QColor("#293442"))
            painter.drawLine(rect.bottomLeft(), rect.bottomRight())
            if selected:
                painter.fillRect(QRectF(left, y, 2, height), QColor("#aef6da"))
            lane = self.lanes[row]
            missing = lane.group is not None and not lane.available
            dot = "#fb8e9d" if missing else GROUP_COLORS[row % len(GROUP_COLORS)] if lane.available else "#8598b2"
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot))
            painter.drawEllipse(QPointF(left + 14, rect.center().y()), 3.5, 3.5)
            painter.setFont(font)
            painter.setPen(QColor("#fb8e9d" if missing else "#e3effa" if selected else "#b8c8db"))
            label_rect = rect.adjusted(24, 0, -64, 0)
            label = painter.fontMetrics().elidedText(lane.title, Qt.TextElideMode.ElideRight, round(label_rect.width()))
            painter.drawText(label_rect, Qt.AlignmentFlag.AlignVCenter, label)
            painter.setFont(numeric)
            if lane.available:
                active = lane.group in self.solo_groups
                solo = self._solo_rect(row)
                painter.setPen(QColor("#f4cd8a" if active else "#344454"))
                painter.setBrush(QColor("#392b24" if active else "#111820"))
                painter.drawRoundedRect(solo, 4, 4)
                painter.setPen(QColor("#f4cd8a" if active else "#9fb3ce"))
                painter.drawText(solo, Qt.AlignmentFlag.AlignCenter, "S")
                count = f"{self.group_counts.get(lane.group, 0):,}"
            else:
                count = "–"
            painter.setPen(QColor("#9aaabb"))
            count_rect = rect.adjusted(self.GUTTER - 35, 0, -8, 0)
            painter.drawText(count_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(count, Qt.TextElideMode.ElideLeft, round(count_rect.width())))
        header = QRectF(left, top, self.GUTTER, self.RULER)
        painter.fillRect(header, QColor("#171e28"))
        painter.setFont(font)
        painter.setPen(QColor("#9aaabb"))
        painter.drawText(header.adjusted(10, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter, "灯位分组")
        painter.drawText(header.adjusted(10, 0, -8, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "灯珠")
        painter.setPen(QColor("#293442"))
        painter.drawLine(header.bottomLeft(), header.bottomRight())
        painter.drawLine(left + self.GUTTER, top, left + self.GUTTER, self.height())

    def _paint_drag(self, painter: QPainter):
        drag = self.drag
        clip = drag.clip
        groups = [self.lanes[drag.row].group] if drag.row != drag.original_row else clip.target_groups
        duration = clip.duration_in(self.program.duration_ms)
        before = overlapping_clips(self.program, clip.id, clip.target_groups, clip.start_ms, duration, layer=clip.track)
        after = overlapping_clips(self.program, clip.id, groups, drag.start_ms, drag.duration_ms, layer=clip.track)
        rows = self.lane_rows(clip) if drag.row == drag.original_row else [drag.row]
        for row in rows:
            item = next((item for item in self._clips_by_lane[row] if item.clip.id == clip.id), None)
            band = item.band if item is not None else 0
            rect = self._clip_rect(row, drag.start_ms, drag.duration_ms, band=band)
            self._draw_clip(painter, clip, rect, row, True, invalid=bool(after - before))

    def _paint_batch_drag(self, painter: QPainter, drag: BatchDrag, rows: range, exposed: QRectF) -> None:
        program_end = self.program.duration_ms
        for row in rows:
            source_row = row - drag.lane_delta
            if not 0 <= source_row < len(self.lanes):
                continue
            max_band = max(0, (self._heights[row] - 12) // self.BAND - 1)
            for item in self._clips_by_lane[source_row]:
                clip = item.clip
                if clip.id not in self.selected_ids:
                    continue
                start = clip.start_ms + drag.time_delta_ms
                duration = program_end - start if clip.until_end else clip.duration_ms
                rect = self._clip_rect(row, start, max(1, duration), band=min(max_band, item.band))
                invalid = start < 0 or duration <= 0 or start + duration > program_end or (
                    drag.lane_delta != 0 and not self.lanes[row].available)
                if rect.intersects(exposed):
                    self._draw_clip(painter, clip, rect, row, True, invalid=invalid, handles=False)

    @staticmethod
    def _clip_title(clip: Clip) -> str:
        title = clip.name
        if clip.blend == "add":
            title += " [加色]"
        if len(clip.target_groups) > 1:
            title += f" · 共享 {len(clip.target_groups)} 组"
        if clip.until_end:
            title += " · 直到节目结束"
        if clip.effect_group_id:
            title += " · 联动"
        return title

    def _draw_clip(self, painter: QPainter, clip: Clip, rect: QRectF, row: int, selected: bool, *,
                   invalid=False, handles=True):
        background = QColor("#171e28")
        if invalid or clip.id in self.missing_clips:
            background = QColor("#492739")
            outline = QColor("#fb8e9d")
        elif clip.kind == "video":
            background = QColor("#30284a")
            outline = QColor("#c0acff")
        else:
            outline = QColor(GROUP_COLORS[row % len(GROUP_COLORS)])
            background = QColor.fromRgbF(
                background.redF() * 0.83 + outline.redF() * 0.17,
                background.greenF() * 0.83 + outline.greenF() * 0.17,
                background.blueF() * 0.83 + outline.blueF() * 0.17,
            )
        path = QPainterPath()
        path.addRoundedRect(rect, 5, 5)
        painter.fillPath(path, background)
        painter.save()
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(6, 9, 17, 118))
        for duration, corner, bottom, sign in (
            (clip.fade_in_ms, rect.topLeft(), rect.bottomLeft(), 1),
            (clip.fade_out_ms, rect.topRight(), rect.bottomRight(), -1),
        ):
            width = min(rect.width(), duration * self.pixels_per_second / 1000)
            if width > 0:
                painter.drawPolygon(QPolygonF([corner, corner + QPointF(sign * width, 0), bottom]))
        if rect.width() >= 22:
            painter.fillRect(QRectF(rect.left() + 5, rect.top() + 5, 2, rect.height() - 10), outline)
            show_duration = rect.width() >= 83 and rect.height() >= 29
            text_rect = rect.adjusted(11, 1, -8, -15 if show_duration else -1)
            text = painter.fontMetrics().elidedText(self._clip_title(clip), Qt.TextElideMode.ElideRight,
                                                    max(0, round(text_rect.width())))
            painter.setPen(QColor("#edf3f6"))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter, text)
            if show_duration:
                numeric = QFont("Consolas")
                numeric.setPixelSize(10)
                painter.setFont(numeric)
                painter.setPen(outline)
                duration = clip.duration_in(self.program.duration_ms) / 1000
                painter.drawText(rect.adjusted(11, 17, -7, -2), Qt.AlignmentFlag.AlignVCenter, f"{duration:.2f} s")
        if selected and handles and rect.width() >= 15:
            painter.setPen(QPen(QColor(255, 255, 255, 210), 1.25))
            for x in (rect.left() + 4, rect.right() - 4):
                painter.drawLine(QPointF(x, rect.center().y() - 5), QPointF(x, rect.center().y() + 5))
        painter.restore()
        painter.strokePath(path, QPen(QColor("#aef6da") if selected and not invalid else outline, 1.6 if selected else 1))
