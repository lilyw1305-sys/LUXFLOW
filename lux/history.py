"""Document edit history. Point snapshots are shared between the history and preview."""

from copy import copy, deepcopy
from dataclasses import dataclass, fields, replace

from .models import Layout, Point, Project


@dataclass
class Edit:
    kind: str
    fields: dict
    points: dict
    order: tuple | None


class DocumentHistory:
    def __init__(self, document: Project | Layout, limit: int = 100):
        self.document = document
        self.limit = limit
        self.entries: list[Edit] = []
        self.index = 0
        self._tokens = [object()]
        self._saved = self.checkpoint
        self._fields = {name: deepcopy(value) for name, value in self._values("all")}
        self._points = {p.id: copy(p) for p in self.layout.points}
        self._order = tuple(self._points)
        self._gesture_start = None

    @property
    def layout(self) -> Layout:
        return self.document.layout if isinstance(self.document, Project) else self.document

    def preview_layout(self) -> Layout:
        # Entries are replaced on edit. The worker can finish rendering the old list safely.
        return Layout(points=[self._points[key] for key in self._order])

    def _values(self, kind):
        if kind in ("content", "all") and isinstance(self.document, Project):
            for key in ("name", "programs", "assets", "presets"):
                yield ("project", key), getattr(self.document, key)
        if kind in ("layout", "all", "geometry", "settings", "devices", "wiring", "grid", "layout_name"):
            for key, include in (("name", "layout_name"), ("grid_mm", "grid"), ("players", "settings"),
                                 ("fixtures", "geometry")):
                if kind in ("layout", "all", include) or (kind in ("devices", "wiring") and key == "players"):
                    yield ("layout", key), getattr(self.layout, key)

    @property
    def dirty(self):
        return self.checkpoint is not self._saved

    @property
    def checkpoint(self):
        return self._tokens[self.index]

    def mark_saved(self, checkpoint=None):
        self._saved = self.checkpoint if checkpoint is None else checkpoint

    def migrate_assets(self, paths):
        """Apply save-time extraction to matching embedded assets in every history state."""
        key = ("project", "assets")
        states = [self._fields.get(key, [])]
        for edit in self.entries:
            states.extend(edit.fields.get(key, ()))
        for assets in states:
            for asset in assets:
                if asset.embedded and asset.id in paths:
                    asset.path = paths[asset.id]
                    asset.embedded = False

    def begin_gesture(self):
        self._gesture_start = self.index

    def end_gesture(self):
        self._gesture_start = None

    def record(self, kind: str, affected=None):
        changed_fields = {}
        for name, value in self._values(kind):
            old = self._fields[name]
            if old != value:
                new = self._copy_programs(value, old) if name == ("project", "programs") else deepcopy(value)
                changed_fields[name] = old, new
                self._fields[name] = new

        changed_points = {}
        order = None
        if kind in ("all", "layout", "geometry", "wiring", "groups"):
            if len(self._order) != len(self.layout.points):
                affected = None
            if affected is None:
                affected = self.layout.points
                keys = tuple(p.id for p in affected)
                if keys != self._order:
                    for key in self._points.keys() - set(keys):
                        changed_points[key] = self._points.pop(key), None
                    order = self._order, keys
                    self._order = keys
            for point in affected:
                old = self._points.get(point.id)
                if old != point:
                    new = copy(point)
                    changed_points[point.id] = old, new
                    self._points[point.id] = new
        if not (changed_fields or changed_points or order):
            return
        del self.entries[self.index:]
        del self._tokens[self.index + 1:]
        if self._gesture_start is not None and self.index > self._gesture_start and kind == "content":
            current = self.entries[-1]
            for key, (old, new) in changed_fields.items():
                current.fields[key] = current.fields.get(key, (old,))[0], new
            if all(before == after for before, after in current.fields.values()):
                self.entries.pop()
                self._tokens.pop()
                self.index -= 1
            else:
                self._tokens[self.index] = object()
            return
        self.entries.append(Edit(kind, changed_fields, changed_points, order))
        self._tokens.append(object())
        self.index += 1
        if len(self.entries) > self.limit:
            self.entries.pop(0)
            self._tokens.pop(0)
            self.index -= 1
            if self._gesture_start is not None:
                self._gesture_start -= 1

    @staticmethod
    def _copy_programs(programs, previous):
        """Unchanged programs and clips can share their previous immutable history snapshot."""
        old_programs = {program.id: program for program in previous}
        result = []
        for program in programs:
            old = old_programs.get(program.id)
            if old == program:
                result.append(old)
                continue
            old_clips = {clip.id: clip for clip in old.clips} if old else {}
            clips = []
            for clip in program.clips:
                prior = old_clips.get(clip.id)
                clips.append(prior if prior == clip else deepcopy(clip))
            result.append(replace(program, clips=clips))
        return result

    def step(self, redo=False):
        if (redo and self.index == len(self.entries)) or (not redo and self.index == 0):
            return None
        self.end_gesture()
        edit = self.entries[self.index if redo else self.index - 1]
        slot = int(redo)
        for (owner, key), values in edit.fields.items():
            value = values[slot]
            model = self.document if owner == "project" else self.layout
            setattr(model, key, deepcopy(value))
            self._fields[owner, key] = value
        if edit.points or edit.order:
            live = {p.id: p for p in self.layout.points}
            for key, values in edit.points.items():
                point = values[slot]
                if point is None:
                    live.pop(key, None)
                    self._points.pop(key, None)
                else:
                    if key in live:
                        for field in fields(Point):
                            setattr(live[key], field.name, getattr(point, field.name))
                    else:
                        live[key] = copy(point)
                    self._points[key] = point
            if edit.order:
                self._order = edit.order[slot]
                self.layout.points[:] = [live[key] for key in self._order]
        self.index += 1 if redo else -1
        return edit.kind
