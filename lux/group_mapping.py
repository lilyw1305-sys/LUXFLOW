"""Preview and apply simultaneous changes to layout and clip group names."""

from collections import Counter
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QDialogButtonBox, QHeaderView, QLabel, QListWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .chrome import FramelessDialog
from .hardware import group_label
from .models import Clip, Point, Project


@dataclass
class GroupChanges:
    points: list[tuple[Point, str]]
    clips: list[tuple[Clip, list[str]]]
    programs: list[tuple[str, int]]

    def apply(self) -> None:
        for point, target in self.points:
            point.group = target
        for clip, targets in self.clips:
            clip.target_groups = targets


def plan_group_changes(project: Project, replacements: dict[str, str]) -> GroupChanges:
    mapping = {source: target for source, target in replacements.items() if source != target}
    existing = {p.group for p in project.layout.points}
    final = {mapping.get(name, name) for name in existing}
    for source, target in mapping.items():
        if target not in final:
            raise ValueError(f"「{group_label(source)}」的目标「{group_label(target)}」没有灯位。")
    points = [(p, mapping[p.group]) for p in project.layout.points if p.group in mapping]
    clips = []
    programs = []
    for program in project.programs:
        count = 0
        for clip in program.clips:
            if not any(group in mapping for group in clip.target_groups):
                continue
            targets = list(dict.fromkeys(mapping.get(group, group) for group in clip.target_groups))
            clips.append((clip, targets))
            count += 1
        if count:
            programs.append((program.name, count))
    return GroupChanges(points, clips, programs)


class GroupMappingDialog(FramelessDialog):
    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.setWindowTitle("批量修改灯位分组")
        self.resize(590, 530)
        self.project = project
        self.changes = GroupChanges([], [], [])
        counts = Counter(p.group for p in project.layout.points)
        sources = dict.fromkeys(counts)
        for program in project.programs:
            for clip in program.clips:
                sources.update(dict.fromkeys(clip.target_groups))
        content = QWidget()
        panel = QVBoxLayout(content)
        instruction = QLabel("选择目标分组，或输入新的名称为整组改名。所有更改将同时应用到布灯图和节目。")
        instruction.setWordWrap(True)
        panel.addWidget(instruction)
        table = QTableWidget(len(sources), 2)
        table.setHorizontalHeaderLabels(["原分组", "目标分组"])
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        targets = QStandardItemModel(table)
        for source in sources:
            option = QStandardItem(group_label(source))
            option.setData(source, Qt.ItemDataRole.UserRole)
            targets.appendRow(option)
        self.fields = {}
        for row, source in enumerate(sources):
            label = group_label(source)
            info = f"{counts[source]} 颗" if source in counts else "缺失"
            item = QTableWidgetItem(f"{label}（{info}）")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 0, item)
            field = QComboBox()
            field.setEditable(True)
            field.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            field.setModel(targets)
            field.setCurrentIndex(row)
            table.setCellWidget(row, 1, field)
            self.fields[source] = field
        panel.addWidget(table, 2)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.affected = QListWidget()
        panel.addWidget(self.summary)
        panel.addWidget(self.affected, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.apply_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.apply_button.setText("应用修改")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        panel.addWidget(self.buttons)
        self.set_client_widget(content)
        for field in self.fields.values():
            field.currentTextChanged.connect(self._update_preview)
            field.currentIndexChanged.connect(self._update_preview)
        self._update_preview()

    def _update_preview(self):
        mapping = {}
        for source, field in self.fields.items():
            index = field.currentIndex()
            if index >= 0 and field.currentText() == field.itemText(index):
                mapping[source] = field.itemData(index)
            else:
                mapping[source] = field.currentText().strip()
        self.affected.clear()
        try:
            self.changes = plan_group_changes(self.project, mapping)
        except ValueError as error:
            self.changes = GroupChanges([], [], [])
            self.summary.setText(str(error))
        else:
            self.summary.setText(f"将修改 {len(self.changes.points):,} 颗灯位、"
                                 f"{len(self.changes.programs)} 个节目中的 {len(self.changes.clips)} 个片段。")
            self.affected.addItems([f"{name} · {count} 个片段" for name, count in self.changes.programs])
        self.apply_button.setEnabled(bool(self.changes.points or self.changes.clips))
