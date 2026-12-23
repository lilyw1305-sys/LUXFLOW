"""PySide6 desktop editor and standalone preview windows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass, replace
import json
from pathlib import Path
from threading import Condition, Event
from time import monotonic

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, QStandardPaths, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QImage, QKeySequence, QLinearGradient, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .ai_plan import EditContext, Reply, validate_reply
from .ai_ui import AssistantPanel
from .chrome import ElidedLabel, FramelessDialog, FramelessWindow, WrappingToolbar, set_tone
from .history import DocumentHistory
from .formats import (
    CancelledError,
    PlaybackProgram,
    PlaybackReader,
    collect_project,
    load_project,
    read_map,
    save_project,
    write_map,
)
from .group_mapping import GroupMappingDialog
from .hardware import can_fill_pixels, group_label, hardware_wiring_issues, missing_groups, pixel_group_status
from .hardware_ui import MAP_FILTER, HardwareDocument, PlayerSettings
from .layout_icons import GROUP_COLORS, tool_icon
from .layout_ui import LayoutCanvas, LayoutEditor, open_layout_viewer
from .ledc import LEDCReader
from .models import MAX_DURATION_MS, Asset, Clip, Layout, Preset, Program, Project, new_id, new_project
from .models import first_frame_at_or_after, frame_at_time, frame_time_ms
from .procedural import SOURCE as PROCEDURAL, compile_effect, parameter_values, validate_parameters
from .render import (
    EFFECTS, PIXEL_FILL_BASES, PIXEL_FILL_ORDERS, compile_layout, effect_defaults, fill_order_label,
    render_frame, valid_pixel_fill, video_defaults,
)
from .tf_playback import ExportSummary, export_ledc
from .ui_timeline import Timeline, occupied_layers, overlapping_clips, overlay_layer, time_label
from .video import VideoSource, probe_video


THEME = """
QWidget { color: #edf3f6; font: 12px "Microsoft YaHei UI"; }
QMainWindow, QDialog { background: #10141a; }
QFrame#panel { background: #171e28; border: 1px solid #293442; border-radius: 12px; }
QFrame#subcard { background: #111820; border: 1px solid #293442; border-radius: 8px; }
QFrame#projectStatus, QFrame#segmentShell { background: transparent; border: 0; }
QFrame#sectionDivider { background: #293442; border: 0; }
QWidget#canvasToolbar, QWidget#timelineToolbar { border-bottom: 1px solid #293442; }
QLabel#panelTitle { color: #edf3f6; font-size: 14px; font-weight: bold; }
QLabel#pageTitle { color: #edf3f6; font-size: 21px; font-weight: bold; }
QLabel#projectBrand { color: #edf3f6; font-size: 15px; font-weight: bold; }
QLabel#secondary, QLabel#toolSection { color: #9aaabb; background: transparent; }
QLabel#toolSection { padding-top: 4px; padding-bottom: 2px; }
QLabel#projectName { color: #9aaabb; font-size: 11px; }
QLabel#projectCount { color: #9aaabb; }
QFrame#projectDot { border-radius: 4px; background: #7187a4; }
QFrame#projectDot[tone="warning"] { background: #f4cd8a; }
QFrame#projectDot[tone="success"] { background: #aef6da; }
QLabel#pendingBadge {
    background: #f4cd8a; color: #302113; border-radius: 7px;
    padding: 0 4px; font: bold 11px Consolas;
}
QLabel#modeChip, QLabel#stageSummary, QLabel#kindPill, QLabel#groupPill, QLabel#numberPill, QLabel#loadBadge {
    background: #111820; border: 1px solid #293442; border-radius: 7px; padding: 3px 6px;
}
QLabel#modeChip, QLabel#kindPill { color: #aef6da; border-color: #3a6559; }
QLabel#groupPill { background: #1e2733; color: #c5d5e8; }
QLabel#stageSummary { color: #9aaabb; }
QLabel#numberPill, QLabel#loadBadge { color: #bccce0; font-family: Consolas; }
QLabel#loadBadge[tone="error"] { color: #fb8e9d; border-color: #654052; }
QLabel#kindPill[tone="muted"] { color: #9aaabb; border-color: #293442; }
QLabel#capacityStatus { color: #aef6da; background: #203b36; border-radius: 7px; padding: 8px 10px; }
QLabel#capacityStatus[tone="error"] { color: #fb8e9d; background: #492739; }
QLabel#deviceTitle { color: #edf3f6; font-size: 21px; font-weight: bold; }
QLabel#inspectTitle { color: #edf3f6; font-size: 19px; font-weight: bold; }
QLabel#channelName { color: #e9f4ff; font: bold 14px Consolas; }
QLabel#timecode { color: #edf3f6; font: 14px Consolas; }
QLabel#coordinates { color: #aef6da; font: 12px Consolas; }
QFrame#canvasHud, QLabel#canvasHud, QLabel#stageHud {
    background: rgba(7, 12, 20, 228); border: 1px solid #26374c; border-radius: 6px; color: #cbd8e9;
}
QLabel#stageHud { background: transparent; border: 0; color: #9aaabb; font: 11px Consolas; }
QLabel#layoutWarning { color: #fb8e9d; }
QFrame#migrationNotice { background: #221e25; border: 1px solid #926646; border-radius: 8px; }
QLabel#migrationTitle { color: #f4cd8a; font-weight: bold; }

QPushButton, QToolButton[role="layoutTool"] {
    background: #111820; border: 1px solid #293442; border-radius: 6px;
    padding: 4px 8px; min-height: 16px;
}
QPushButton:hover, QToolButton[role="layoutTool"]:hover { background: #1e2733; border-color: #529f94; }
QPushButton:focus, QToolButton[role="layoutTool"]:focus { border-color: #aef6da; }
QPushButton:checked, QPushButton:pressed { background: #203b36; border-color: #aef6da; color: #b8f4e7; }
QPushButton:disabled, QToolButton[role="layoutTool"]:disabled { color: #7486a0; background: #151e2b; border-color: #253246; }
QPushButton[role="primary"] {
    background: #aef6da; color: #122722; border-color: #aef6da; font-weight: bold;
}
QPushButton[role="primary"]:hover { background: #d0ffe9; }
QPushButton[role="primary"]:disabled { background: #233631; color: #839f9b; border-color: #2c5250; }
QPushButton[role="danger"] { color: #fb8e9d; border-color: #664054; }
QPushButton[role="danger"]:hover { background: #392735; border-color: #fb8e9d; }
QPushButton[role="danger"]:disabled { color: #856777; border-color: #443345; }
QPushButton[role="workspaceSegment"], QPushButton[role="librarySegment"] {
    border-color: transparent; background: transparent; color: #c5d0dc; padding: 6px 10px;
}
QPushButton[role="workspaceSegment"][hasBadge="true"] { padding-right: 30px; }
QPushButton[role="workspaceSegment"]:hover, QPushButton[role="librarySegment"]:hover { color: #edf3f6; background: #1e2733; }
QPushButton[role="workspaceSegment"]:focus, QPushButton[role="librarySegment"]:focus { border-color: #aef6da; }
QPushButton[role="workspaceSegment"]:checked, QToolButton[role="layoutTool"]:checked {
    background: #203b36; color: #aef6da; border-color: #356158; font-weight: bold;
}
QPushButton[role="workspaceSegment"]:checked:hover { background: #294a42; }
QPushButton[role="librarySegment"] { padding: 4px 9px; border-radius: 0; }
QPushButton[role="librarySegment"]:checked { border-bottom: 2px solid #aef6da; color: #aef6da; }
QPushButton[role="quiet"] { border-color: transparent; background: transparent; color: #c5d0dc; }
QPushButton[role="quiet"]:hover { background: #1e2733; }
QPushButton[role="quiet"]:checked { background: #203b36; color: #aef6da; border-color: #356158; }
QPushButton[role="status"] { padding: 3px 7px; border-radius: 8px; }
QPushButton[role="status"][tone="success"] { color: #aef6da; border-color: #345c58; }
QPushButton[role="status"][tone="error"] { color: #fb8e9d; border-color: #78475b; }
QToolButton[role="layoutTool"] { padding: 3px 6px; }
QToolButton[role="layoutTool"][toggle="view"]:checked { background: #1d3c42; color: #a9f3e4; }
QCheckBox { spacing: 6px; }
QCheckBox:disabled { color: #7487a3; }
QCheckBox::indicator { width: 12px; height: 12px; background: #111820; border: 1px solid #425775; border-radius: 3px; }
QCheckBox::indicator:checked { background: #aef6da; border: 2px solid #274c45; width: 10px; height: 10px; }
QCheckBox::indicator:disabled { border-color: #35455d; background: #182132; }

QMenu { background: #1e2733; border: 1px solid #293442; padding: 3px; }
QMenu::item { padding: 6px 18px; border-radius: 4px; }
QMenu::item:selected { background: #2c4b62; }
QMenu::separator { background: #354862; height: 1px; margin: 4px 8px; }
QListWidget, QScrollArea, QAbstractSpinBox, QComboBox, QLineEdit, QPlainTextEdit, QTreeWidget, QTabWidget::pane {
    background: #111820; border: 1px solid #293442; border-radius: 6px;
}
QPlainTextEdit { padding: 5px; selection-background-color: #365c52; }
QScrollArea#assistantChat, QWidget#assistantChatBody { background: #171e28; border: 0; }
QLabel#assistantService { background: #30284a; color: #c0acff; border-radius: 5px; font-weight: bold; }
QLabel#assistantSelection { color: #9aaabb; }
QFrame#assistantActivity { background: #182d30; border: 1px solid #315653; border-radius: 9px; }
QLabel#activityTitle { color: #aef6da; font-weight: bold; }
QLabel#activityClock { color: #aef6da; font: bold 14px Consolas; }
QLabel#activityDetail { color: #c0cfd6; font-size: 11px; }
QProgressBar#activityPulse { background: #294344; border: 0; }
QProgressBar#activityPulse::chunk { background: #78e2c2; }
QLabel#assistantCache, QLabel#assistantEmpty, QLabel#assistantKeys { color: #9aaabb; font-size: 11px; }
QFrame#assistantDraft { background: #30284a; border: 1px solid #54446b; border-radius: 9px; }
QLabel#assistantDraftTitle { color: #ded3ff; font-weight: bold; }
QListWidget#assistantChanges { background: transparent; border: 0; }
QWidget[chatSide] { border: 1px solid #293442; border-radius: 9px; background: #171e28; }
QWidget[chatSide="own"] { background: #1e2733; border-color: #344452; }
QTextEdit#assistantBubbleText { border: 0; padding: 0; background: transparent; }
QWidget[chatSide="own"] QTextEdit#assistantBubbleText { color: #ecfff8; }
QListWidget::item { padding: 5px 8px; border-radius: 4px; }
QListWidget::item:selected { background: #203b36; color: #d1f6ec; }
QListWidget::item:hover { background: #1e2733; }
QListWidget#exportPrograms::item { padding: 10px 12px; border-bottom: 1px solid #293442; }
QListWidget#programCards, QListWidget#assetCards, QListWidget#deviceCards,
QTreeWidget#portCards, QScrollArea#timelineScroll {
    background: transparent; border: 0;
}
QScrollArea#flatScroll { background: #171e28; border: 0; }
QWidget#scrollBody, QWidget#scrollViewport { background: #171e28; }
QAbstractSpinBox, QComboBox, QLineEdit { padding: 3px 6px; min-height: 17px; }
QLineEdit#layoutTitle { border-color: transparent; background: transparent; font-size: 19px; font-weight: bold; }
QLineEdit#layoutTitle:focus { border-color: #aef6da; background: #111820; }
QAbstractSpinBox, QComboBox#numericChoice { font-family: Consolas; }
QAbstractSpinBox#programNumber { background: transparent; border-color: transparent; padding: 2px 3px; }
QAbstractSpinBox:focus, QComboBox:focus, QLineEdit:focus { border-color: #aef6da; }
QTabWidget::pane { background: #171e28; border-radius: 10px; }
QTabBar::tab { background: #171e28; padding: 7px 14px; margin: 0 4px 4px 0; border: 1px solid #293442; border-radius: 6px; }
QTabBar::tab:selected { background: #203b36; color: #aef6da; border-color: #356158; }
QSplitter::handle { background: #10141a; }
QScrollBar:vertical, QScrollBar:horizontal { background: transparent; }
QScrollBar:vertical { width: 7px; }
QScrollBar:horizontal { height: 7px; }
QScrollBar::handle { background: #3f526b; border-radius: 3px; min-height: 18px; min-width: 18px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSlider::groove:horizontal { height: 4px; background: #31445d; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #aef6da; border-radius: 2px; }
QSlider::handle:horizontal { background: #aef6da; width: 12px; margin: -4px 0; border-radius: 6px; }
QSlider::handle:horizontal:hover { background: #d0ffe9; }
QProgressBar#portLoad { border: 0; border-radius: 3px; background: #293442; }
QProgressBar#portLoad::chunk { border-radius: 3px; background: #aef6da; }
QStatusBar { background: #151a22; color: #9aaabb; border-top: 1px solid #293442; }
QStatusBar::item { border: 0; }
"""

ASSET_FILTER = "视频文件 (*.mp4 *.mov *.mkv *.webm);;所有文件 (*)"
PROJECT_FILTER = "灯光工程 (*.luxproj)"
PLAYBACK_FILTER = "灯光播放文件 (*.luxplay)"
USER_DATA = Qt.ItemDataRole.UserRole
ITEM_DETAIL = USER_DATA + 1
ITEM_COLORS = USER_DATA + 2
ITEM_MISSING = USER_DATA + 3
LAYOUT_PAGE, EFFECTS_PAGE, PLAYERS_PAGE = range(3)

EFFECT_LOOK = {
    "rainbow": ("全彩光谱流动", ("#ef646e", "#f4cd8a", "#aef6da", "#47bedb", "#a375eb")),
    "flow": ("双色定向波浪", ("#17223d", "#00d9ff", "#17223d")),
    "breath": ("平滑明暗脉动", ("#142235", "#38bdf8", "#142235")),
    "chase": ("明亮光点依次追逐", ("#242231", "#242231", "#f4cd8a", "#242231", "#242231")),
    "ripple": ("由中心向外扩散", ("#2dd4bf", "#1f293f")),
    "gradient": ("按空间方向混合双色", ("#00d9ff", "#883bfa")),
    "sparkle": ("随机灯位产生闪点", ("#303745", "#ecf5ff", "#303745", "#ecf5ff", "#303745")),
    "solid": ("单色恒定照明", ("#00d9ff", "#00d9ff")),
    "blink": ("按节拍切换亮暗", ("#fb7185", "#fb7185", "#253153", "#253153")),
}


def make_button(text: str, action=None, *, primary=False, icon=None) -> QPushButton:
    button = QPushButton(text)
    if primary:
        button.setProperty("role", "primary")
    if icon:
        button.setIcon(tool_icon(icon, dark=primary))
        button.setIconSize(QSize(15, 15))
    if action is not None:
        button.clicked.connect(action)
    return button


def _transport_button(icon: str, label: str, action) -> QPushButton:
    button = make_button("", action, icon=icon)
    button.setFixedWidth(30)
    button.setAccessibleName(label)
    button.setToolTip(label)
    return button


def _video_file_available(asset: Asset) -> bool:
    try:
        return asset.path is not None and Path(asset.path).is_file()
    except OSError:
        return False


def heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("panelTitle")
    return label


def hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("secondary")
    label.setWordWrap(True)
    return label


def _divider() -> QFrame:
    divider = QFrame()
    divider.setObjectName("sectionDivider")
    divider.setFixedHeight(1)
    return divider


class _Segments(QFrame):
    def __init__(self, labels: tuple[str, ...], symbols: tuple[str, ...] | None = None):
        super().__init__()
        self.setObjectName("segmentShell")
        self.group = QButtonGroup(self)
        self.buttons: list[QPushButton] = []
        shell = QHBoxLayout(self)
        shell.setContentsMargins(3, 3, 3, 3)
        shell.setSpacing(2)
        for index, label in enumerate(labels):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setProperty("role", "workspaceSegment" if symbols else "librarySegment")
            if symbols:
                symbol = symbols[index]
                button.setIconSize(QSize(15, 15))
                button.setIcon(tool_icon(symbol))
                button.toggled.connect(lambda checked, item=button, icon=symbol: item.setIcon(tool_icon(icon, accent=checked)))
            self.group.addButton(button, index)
            self.buttons.append(button)
            shell.addWidget(button)
        self.activate(0)

    def activate(self, index: int) -> None:
        self.buttons[index].setChecked(True)


class _EditorRow(QStyledItemDelegate):
    """Present program and library metadata without changing item selection or activation."""

    def __init__(self, parent, kind: str):
        super().__init__(parent)
        self.kind = kind
        self.height = {"program": 48, "effect": 47, "video": 49}[kind]
        self.normal = QFont("Microsoft YaHei UI")
        self.normal.setPixelSize(12)
        self.numeric = QFont("Consolas")
        self.numeric.setPixelSize(11)
        self.film_icon = tool_icon("film", accent=True)
        self.effect_icon = tool_icon("spark", dark=True)

    def sizeHint(self, option, index):
        return QSize(190, self.height)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        state = option.state
        selected = bool(state & QStyle.StateFlag.State_Selected)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        row = QRectF(option.rect).adjusted(1, 1, -2, -2)
        if selected or hovered or self.kind == "video":
            painter.setPen(QColor("#356158" if selected else "#293442"))
            painter.setBrush(QColor("#203b36" if selected else "#1e2733" if hovered else "#111820"))
            painter.drawRoundedRect(row, 6, 6)
        detail = index.data(ITEM_DETAIL)
        text = index.data() or ""
        if self.kind == "program":
            self._draw_program(painter, row, text, detail or "")
        elif self.kind == "effect":
            self._draw_effect(painter, row, text, detail or "", index.data(ITEM_COLORS))
        else:
            self._draw_video(painter, row, text, detail or ("", ""), bool(index.data(ITEM_MISSING)))
        painter.restore()

    @staticmethod
    def _text(painter, box: QRectF, text: str, color: str) -> None:
        painter.setPen(QColor(color))
        title = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(0, round(box.width())))
        painter.drawText(box, Qt.AlignmentFlag.AlignVCenter, title)

    def _draw_program(self, painter, row: QRectF, name: str, detail: str) -> None:
        self.film_icon.paint(painter, round(row.left() + 10), round(row.top() + 14), 16, 16)
        painter.setFont(self.normal)
        self._text(painter, row.adjusted(34, 3, -8, -21), name, "#edf3f6")
        painter.setFont(self.numeric)
        self._text(painter, row.adjusted(34, 23, -8, -3), detail, "#9aaabb")

    def _draw_effect(self, painter, row: QRectF, name: str, detail: str, colors) -> None:
        swatch = QRectF(row.left() + 7, row.top() + 8, 28, 28)
        gradient = QLinearGradient(swatch.topLeft(), swatch.bottomRight())
        for n, color in enumerate(colors):
            shade = QColor(str(color))
            gradient.setColorAt(n / (len(colors) - 1), shade if shade.isValid() else QColor("#aef6da"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(swatch, 6, 6)
        self.effect_icon.paint(painter, round(swatch.left() + 6), round(swatch.top() + 6), 16, 16)
        painter.setFont(self.normal)
        self._text(painter, row.adjusted(44, 3, -6, -18), name, "#edf3f6")
        self._text(painter, row.adjusted(44, 22, -6, -3), detail, "#9aaabb")

    def _draw_video(self, painter, row: QRectF, name: str, detail, missing: bool) -> None:
        painter.setFont(self.normal)
        self._text(painter, row.adjusted(8, 3, -8, -20), name, "#edf3f6")
        left = row.left() + 8
        for index, value in enumerate(detail):
            warning = missing and index == 1
            painter.setFont(self.normal if warning else self.numeric)
            width = painter.fontMetrics().horizontalAdvance(value) + 12
            badge = QRectF(left, row.top() + 24, width, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#472934" if warning else "#1e2733"))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor("#fb8e9d" if warning else "#a8bdd8"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, value)
            left += width + 5


def _editor_list(kind: str) -> QListWidget:
    listing = QListWidget()
    listing.setObjectName("programCards" if kind == "program" else "assetCards")
    listing.setItemDelegate(_EditorRow(listing, kind))
    listing.setUniformItemSizes(True)
    listing.setMouseTracking(True)
    listing.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return listing


class _ExportProgramRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(360, 44)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        opts = QStyleOptionViewItem(option)
        self.initStyleOption(opts, index)
        style = self.parent().style()
        check = style.subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, opts, opts.widget)
        selected = bool(opts.state & QStyle.StateFlag.State_Selected)
        box = QRectF(opts.rect).adjusted(1, 2, -2, -2)
        painter.setPen(QColor("#356158" if selected else "#293442"))
        painter.setBrush(QColor("#203b36" if selected else "#111820"))
        painter.drawRoundedRect(box, 6, 6)
        on = opts.checkState == Qt.CheckState.Checked
        painter.setPen(QColor("#aef6da" if on else "#77899b"))
        painter.setBrush(QColor("#aef6da" if on else "#111820"))
        painter.drawRoundedRect(QRectF(check), 3, 3)
        if on:
            tool_icon("finish", dark=True).paint(painter, check)
        fps, duration = index.data(ITEM_DETAIL)
        x, y, right, height = box.left(), box.top(), box.right(), box.height()
        mono = QFont("Consolas")
        mono.setPixelSize(12)
        painter.setFont(mono)
        painter.setPen(QColor("#9aaabb"))
        painter.drawText(QRectF(x + 32, y, 49, height), Qt.AlignmentFlag.AlignVCenter, f"{index.row() + 1:03d}")
        painter.drawText(QRectF(right - 183, y, 80, height), Qt.AlignmentFlag.AlignVCenter, fps)
        painter.drawText(QRectF(right - 92, y, 91, height), Qt.AlignmentFlag.AlignVCenter, duration)
        painter.setFont(opts.font)
        name = QRectF(x + 90, y, max(0, box.width() - 288), height)
        _EditorRow._text(painter, name, index.data(), "#edf3f6")
        painter.restore()


class FileJob(QThread):
    progress = Signal(object, object, str)

    def __init__(self, task: Callable, parent=None):
        super().__init__(parent)
        self.task = task
        self.stop_requested = Event()
        self.output = None
        self.error: str | None = None
        self.cancelled = False
        self.last_report = 0.0
        self.last_stage = ""

    def report(self, done: int, total: int, stage: str = ""):
        now = monotonic()
        if stage != self.last_stage or done == total or now - self.last_report >= 0.075:
            self.last_report = now
            self.last_stage = stage
            self.progress.emit(done, total, stage)

    def run(self):
        try:
            self.output = self.task(self.stop_requested.is_set, self.report)
        except CancelledError:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


class PreviewWorker(QThread):
    rendered = Signal(int, int, object)
    failed = Signal(int, str)
    media_missing = Signal(int, str)
    DECODER_IDLE_SECONDS = 1.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.condition = Condition()
        self.stop_requested = Event()
        self.pending = None

    def submit(self, revision, layout, assets, program, frame):
        with self.condition:
            self.pending = (revision, layout, assets, program, frame)
            self.condition.notify()

    def shutdown(self):
        self.stop_requested.set()
        with self.condition:
            self.pending = None
            self.condition.notify()
        self.wait()

    def run(self):
        current_layout = None
        current_assets = None
        current_program = None
        render_program = None
        missing_assets = {}
        has_video = False
        compiled = None
        video = None
        try:
            while not self.stop_requested.is_set():
                with self.condition:
                    self.condition.wait_for(
                        lambda: self.pending is not None or self.stop_requested.is_set(),
                        timeout=self.DECODER_IDLE_SECONDS if video is not None else None,
                    )
                    pending, self.pending = self.pending, None
                if pending is None:
                    if self.stop_requested.is_set():
                        break
                    if video is not None:
                        video.close()
                        video = None
                        current_assets = None
                    continue
                revision, layout, assets, program, frame = pending
                try:
                    if frame is None:
                        if video is not None:
                            video.close()
                            video = None
                        current_assets = None
                        continue
                    if current_layout is not layout:
                        compiled = compile_layout(layout)
                        current_layout = layout
                    if current_assets is not assets:
                        if video is not None:
                            video.close()
                        video = None
                        current_assets = assets
                        current_program = None
                        missing_assets = {asset.id: asset.name for asset in assets if not _video_file_available(asset)}
                    if current_program is not program:
                        current_program = render_program = program
                        missing = {clip.source for clip in program.clips
                                   if clip.kind == "video" and clip.source in missing_assets}
                        if missing:
                            visible = [clip for clip in program.clips if clip.kind != "video" or clip.source not in missing]
                            render_program = replace(program, clips=visible)
                            names = sorted(missing_assets[asset_id] for asset_id in missing)
                            display = "、".join(names[:3])
                            if len(names) > 3:
                                display += f" 等 {len(names)} 项"
                            self.media_missing.emit(revision, display)
                        has_video = any(clip.kind == "video" for clip in render_program.clips)
                        if not has_video and video is not None:
                            video.close()
                            video = None
                    if video is None and has_video:
                        video = VideoSource(assets, cancel=self.stop_requested.is_set)
                    colors = render_frame(render_program, frame, compiled, video)
                    if not self.stop_requested.is_set():
                        self.rendered.emit(revision, frame, colors)
                except Exception as exc:
                    if not self.stop_requested.is_set():
                        self.failed.emit(revision, str(exc) or type(exc).__name__)
        finally:
            if video is not None:
                video.close()


class PlaybackCanvas(QWidget):
    def __init__(self, layout, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 240)
        self.points = np.asarray([(point.x_mm, point.y_mm) for point in layout.points], dtype=np.float64).reshape(-1, 2)
        self.colors = None
        self.draw_size = None
        self.pixels = None

    def set_frame(self, colors):
        self.colors = colors
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d131b"))
        if self.colors is None or not len(self.points):
            return
        width, height = min(1920, self.width()), min(1080, self.height())
        if self.draw_size != (width, height):
            margin = 24
            center = (self.points.max(axis=0) + self.points.min(axis=0)) / 2
            span = np.maximum(self.points.max(axis=0) - self.points.min(axis=0), 1)
            scale = min((width - 2 * margin) / span[0], (height - 2 * margin) / span[1])
            coords = np.int32(np.rint((self.points - center) * scale + (width / 2, height / 2)))
            radius = min(6, max(1, round(35 / len(coords) ** 0.4)))
            offsets = [(x, y) for y in range(-radius, radius + 1) for x in range(-radius, radius + 1) if x * x + y * y <= radius * radius]
            self.pixels = [(coords[:, 0] + x, coords[:, 1] + y) for x, y in offsets]
            self.draw_size = (width, height)
        image_data = np.empty((height, width, 3), dtype=np.uint8)
        image_data[:] = (13, 19, 27)
        for xs, ys in self.pixels:
            image_data[ys, xs] = self.colors
        image = QImage(image_data.data, width, height, image_data.strides[0], QImage.Format.Format_RGB888)
        painter.drawImage(self.rect(), image)


class _PortPlaybackCanvas(QWidget):
    """Show LEDC output in address order, since the format has no layout coordinates."""

    def __init__(self, ports):
        super().__init__()
        offset = 0
        self.outputs = []
        self.colors = []
        for index, port in enumerate(ports, 1):
            if port.pixel_count:
                columns = min(48, port.pixel_count)
                rows = (port.pixel_count + columns - 1) // columns
                rgb = [port.color_order.index(channel) for channel in "RGB"]
                white = port.color_order.index("W") if "W" in port.color_order else None
                self.outputs.append((index, port, offset, columns, rows, rgb, white))
            offset += port.byte_count
        self.setMinimumHeight(max(285, 32 + sum(49 + output[4] * 10 for output in self.outputs)))

    def set_frame(self, data: bytes):
        self.colors = []
        for _index, port, offset, _columns, _rows, rgb, white in self.outputs:
            values = np.frombuffer(data, dtype=np.uint8, count=port.byte_count, offset=offset)
            values = values.reshape(port.pixel_count, len(port.color_order))
            colors = values[:, rgb]
            if white is not None:
                colors = np.minimum(colors.astype(np.uint16) + values[:, [white]], 255).astype(np.uint8)
            self.colors.append(colors)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d131b"))
        painter.setPen(QColor("#192632"))
        for x in range(0, self.width(), 24):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), 24):
            painter.drawLine(0, y, self.width(), y)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.outputs:
            painter.setPen(QColor("#9aaabb"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "此文件没有启用的输出端口")
            return
        top = 14 + max(0, (self.height() - self.minimumHeight()) // 2)
        margin = 24
        width = max(1, self.width() - 2 * margin)
        for output, colors in zip(self.outputs, self.colors):
            index, port, _offset, columns, rows, _rgb, _white = output
            accent = QColor(GROUP_COLORS[(index - 1) % len(GROUP_COLORS)])
            painter.setPen(accent)
            painter.drawText(QPointF(margin, top + 13), f"DATA{index}   ·   {port.pixel_count:,} LED")
            panel = QRectF(margin, top + 22, width, rows * 10 + 13)
            painter.setPen(QColor("#293442"))
            painter.setBrush(QColor("#171e28"))
            painter.drawRoundedRect(panel, 7, 7)
            step = max(1, (width - 24) / max(columns - 1, 1))
            painter.setPen(Qt.PenStyle.NoPen)
            for pixel, (red, green, blue) in enumerate(colors):
                row, col = divmod(pixel, columns)
                color = QColor(int(red), int(green), int(blue)) if red or green or blue else QColor("#293442")
                painter.setBrush(color)
                x = panel.center().x() if columns == 1 else margin + 12 + col * step
                painter.drawEllipse(QPointF(x, top + 33 + row * 10), min(3.2, step * .36), 3.2)
            top += 49 + rows * 10


class PlaybackDialog(FramelessDialog):
    def __init__(self, path: Path, reader: PlaybackReader | LEDCReader, parent=None):
        super().__init__(parent)
        self.ledc = isinstance(reader, LEDCReader)
        self.setWindowTitle(f"{'LEDC 文件校验' if self.ledc else '灯光播放器'} · {path.name}")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1100 if self.ledc else 960, 710 if self.ledc else 590)
        self.reader = reader
        self.entries = (PlaybackProgram(str(reader.program_number), f"节目 {reader.program_number:03d}", reader.fps,
                                        reader.frame_count, 0),) if self.ledc else reader.programs
        self.frame = 0
        self.reference_frame = 0
        self.reference_time = 0.0
        self.timer = QTimer(self, interval=8)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

        content = QWidget()
        view = QVBoxLayout(content)
        view.setContentsMargins(14, 12, 14, 13)
        toolbar = QHBoxLayout()
        view.addLayout(toolbar)
        toolbar.addWidget(heading("LEDC 文件校验" if self.ledc else "节目"))
        self.programs = QComboBox(content)
        for program in self.entries:
            self.programs.addItem(program.name)
        self.programs.currentIndexChanged.connect(self._program_changed)
        self.mode = QComboBox()
        self.mode.addItems(["顺序播放", "循环全部", "循环当前"])
        if self.ledc:
            self.programs.hide()
            toolbar.addWidget(hint(f"{path.parent.name} / {path.name}"), 1)
            crc = QLabel("CRC-32 校验通过")
            crc.setObjectName("capacityStatus")
            toolbar.addWidget(crc)
            if parent is not None:
                toolbar.addWidget(make_button("打开文件", parent.open, icon="folder"))
        else:
            toolbar.addWidget(self.programs, 1)
        toolbar.addWidget(self.mode)
        body = QHBoxLayout()
        view.addLayout(body, 1)
        preview = QFrame()
        preview.setObjectName("panel")
        body.addWidget(preview, 1)
        stage = QVBoxLayout(preview)
        stage.setContentsMargins(12, 11, 12, 12)
        stage.addWidget(heading("端口预览" if self.ledc else "播放预览"))
        if self.ledc:
            self.canvas = _PortPlaybackCanvas(reader.ports)
            canvas_scroll = QScrollArea()
            canvas_scroll.setWidgetResizable(True)
            canvas_scroll.setWidget(self.canvas)
            stage.addWidget(canvas_scroll, 1)
            body.addWidget(self._ledc_details(reader))
        else:
            self.canvas = PlaybackCanvas(reader.layout)
            stage.addWidget(self.canvas, 1)

        controls = QHBoxLayout()
        stage.addLayout(controls)
        self.play_button = make_button("播放", self._toggle, primary=True, icon="play")
        controls.addWidget(_transport_button("previous_frame", "上一帧", lambda: self._step(-1)))
        controls.addWidget(self.play_button)
        controls.addWidget(_transport_button("next_frame", "下一帧", lambda: self._step(1)))
        self.clock = QLabel()
        self.clock.setObjectName("timecode")
        controls.addWidget(self.clock, 1)
        self.scrubber = QSlider(Qt.Orientation.Horizontal)
        self.scrubber.setAccessibleName("播放进度")
        self.scrubber.valueChanged.connect(self._seek)
        stage.addWidget(self.scrubber)
        self.set_client_widget(content)
        self._program_changed(0)

    def _ledc_details(self, reader: LEDCReader):
        details = QScrollArea()
        details.setFixedWidth(280)
        details.setWidgetResizable(True)
        details.setObjectName("flatScroll")
        content = QFrame()
        content.setObjectName("panel")
        details.setWidget(content)
        panel = QVBoxLayout(content)
        panel.setContentsMargins(12, 12, 12, 12)
        panel.addWidget(heading("节目属性"))
        form = QFormLayout()
        for name, value in (("节目编号", f"{reader.program_number:03d}"), ("帧率", f"{reader.fps} fps"),
                            ("帧数", f"{reader.frame_count:,}"), ("时长", f"{reader.frame_count / reader.fps:.3f} s"),
                            ("每帧大小", f"{reader.frame_bytes:,} 字节")):
            form.addRow(hint(name), QLabel(value))
        panel.addLayout(form)
        panel.addWidget(_divider())
        panel.addWidget(heading("端口信息"))
        for index, port in enumerate(reader.ports, 1):
            box = QFrame()
            box.setObjectName("subcard")
            row = QVBoxLayout(box)
            row.setSpacing(2)
            row.addWidget(QLabel(f"DATA{index}"))
            kind = "RGBW" if "W" in port.color_order else "RGB"
            status = kind if port.pixel_count else "停用"
            row.addWidget(hint(f"{port.pixel_count:,} 颗  ·  {port.color_order}  ·  {status}"))
            panel.addWidget(box)
        panel.addStretch()
        return details

    @property
    def program(self):
        return self.entries[self.programs.currentIndex()]

    def _program_changed(self, _index: int):
        self.scrubber.blockSignals(True)
        self.scrubber.setRange(0, self.program.frame_count - 1)
        self.scrubber.blockSignals(False)
        self._seek(0)

    def _seek(self, frame: int):
        self.reference_frame = frame
        self.reference_time = monotonic()
        self._show_frame(frame)

    def _step(self, direction: int):
        self._pause()
        self._seek(max(0, min(self.frame + direction, self.program.frame_count - 1)))

    def _show_frame(self, frame: int):
        self.frame = frame
        self.scrubber.blockSignals(True)
        self.scrubber.setValue(frame)
        self.scrubber.blockSignals(False)
        self.clock.setText(f"{time_label(frame_time_ms(frame, self.program.fps))}   {frame + 1:,} / {self.program.frame_count:,} 帧")
        try:
            if self.ledc:
                self.canvas.set_frame(self.reader.read_frame(frame))
            else:
                data = self.reader.read_frame(self.program.id, frame)
                self.canvas.set_frame(np.frombuffer(data, dtype=np.uint8).reshape(-1, 3))
        except (OSError, ValueError) as exc:
            self._pause()
            QMessageBox.warning(self, "无法读取播放帧", str(exc))

    def _toggle(self):
        if self.timer.isActive():
            self._pause()
            return
        if self.frame >= self.program.frame_count - 1:
            self._seek(0)
        self.reference_frame = self.frame
        self.reference_time = monotonic()
        self.timer.start()
        self.play_button.setText("暂停")
        self.play_button.setIcon(tool_icon("pause", dark=True))

    def _pause(self):
        self.timer.stop()
        self.play_button.setText("播放")
        self.play_button.setIcon(tool_icon("play", dark=True))

    def _tick(self):
        frame = self.reference_frame + int((monotonic() - self.reference_time) * self.program.fps)
        if frame < self.program.frame_count:
            if frame != self.frame:
                self._show_frame(frame)
            return
        mode = self.mode.currentIndex()
        next_index = self.programs.currentIndex() + 1
        if mode == 2:
            self._seek(0)
        elif next_index < len(self.entries):
            self.programs.setCurrentIndex(next_index)
        elif mode == 1:
            self.programs.setCurrentIndex(0)
            self._seek(0)
        else:
            self._pause()
            self._show_frame(self.program.frame_count - 1)

    def done(self, result: int):
        self._pause()
        self.reader.close()
        super().done(result)


class ProgramOrderDialog(FramelessDialog):
    def __init__(self, programs, parent=None, *, players=()):
        super().__init__(parent)
        self.setWindowTitle("导出 TF")
        self.resize(790, 500 + min(3, max(0, len(programs) - 2)) * 40)
        content = QWidget()
        view = QVBoxLayout(content)
        view.setContentsMargins(22, 16, 22, 18)
        view.setSpacing(12)
        title = heading("导出到 TF 卡")
        title.setObjectName("pageTitle")
        view.addWidget(title)
        view.addWidget(hint("勾选要导出的节目。拖动条目可调整播放器的播放顺序。"))
        view.addWidget(_divider())
        view.addWidget(heading("节目与顺序"))
        columns = QHBoxLayout()
        columns.setContentsMargins(33, 0, 4, 0)
        columns.setSpacing(0)
        number = hint("顺序")
        number.setFixedWidth(58)
        columns.addWidget(number)
        columns.addWidget(hint("节目"), 1)
        for text in ("帧率", "时长"):
            label = hint(text)
            label.setFixedWidth(91)
            columns.addWidget(label)
        view.addLayout(columns)
        self.programs = QListWidget()
        self.programs.setObjectName("exportPrograms")
        self.programs.setItemDelegate(_ExportProgramRow(self.programs))
        self.programs.setUniformItemSizes(True)
        self.programs.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.programs.setDefaultDropAction(Qt.DropAction.MoveAction)
        for program in programs:
            item = QListWidgetItem(program.name)
            item.setData(USER_DATA, program.id)
            item.setData(ITEM_DETAIL, (f"{program.fps} fps", time_label(program.duration_ms)))
            item.setToolTip(f"{program.name} · {program.fps} fps · {time_label(program.duration_ms)}")
            item.setCheckState(Qt.CheckState.Checked)
            self.programs.addItem(item)
        view.addWidget(self.programs, 1)

        output = QFrame()
        output.setObjectName("subcard")
        folders = QVBoxLayout(output)
        folders.setContentsMargins(12, 10, 12, 10)
        folders.addWidget(heading("输出结构"))
        names = "  ·  ".join(f"player-{player.number}/" for player in players[:4])
        if len(players) > 4:
            names += f"  ·  共 {len(players)} 台"
        folders.addWidget(hint(names or "player-设备编号/"))
        folders.addWidget(hint("每台设备按节目顺序生成 001.ledc 等文件。根目录附节目清单.csv。"))
        view.addWidget(output)
        summary = QLabel()
        summary.setObjectName("stageSummary")

        def update_summary(*_args):
            count = len(self.ordered_ids())
            summary.setText(f"已选 {count} 个节目  ·  {len(players)} 台播放器  ·  {count * len(players)} 个 LEDC 文件")

        self.programs.itemChanged.connect(update_summary)
        update_summary()
        view.addWidget(summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("选择目录并导出")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setProperty("role", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_selection)
        buttons.rejected.connect(self.reject)
        footer = QHBoxLayout()
        footer.addWidget(hint("编码 → 校验 → 发布"), 1)
        footer.addWidget(buttons)
        view.addLayout(footer)
        self.set_client_widget(content)

    def ordered_ids(self):
        return [
            self.programs.item(row).data(USER_DATA)
            for row in range(self.programs.count())
            if self.programs.item(row).checkState() == Qt.CheckState.Checked
        ]

    def _accept_selection(self):
        if self.ordered_ids():
            self.accept()
        else:
            QMessageBox.information(self, "导出节目包", "请至少勾选一个节目。")


@dataclass(frozen=True)
class _CopiedClip:
    clip: Clip
    row_offsets: tuple[int, ...]
    time_offset_ms: int


@dataclass(frozen=True)
class _PreviewReturn:
    frame: int
    selected_ids: frozenset[str]
    lane: int
    scroll: tuple[int, int]
    center: QPointF
    scale: float


class MainWindow(FramelessWindow):
    def __init__(self):
        super().__init__()
        self.resize(1440, 920)
        self.setMinimumSize(1020, 660)
        palette = self.palette()
        for role, color in (
            (QPalette.ColorRole.Window, "#171e28"),
            (QPalette.ColorRole.Base, "#111820"),
            (QPalette.ColorRole.AlternateBase, "#1e2733"),
            (QPalette.ColorRole.WindowText, "#edf3f6"),
            (QPalette.ColorRole.Text, "#edf3f6"),
            (QPalette.ColorRole.Button, "#111820"),
            (QPalette.ColorRole.ButtonText, "#edf3f6"),
            (QPalette.ColorRole.Highlight, "#365c52"),
            (QPalette.ColorRole.HighlightedText, "#f1fff9"),
        ):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet(THEME)
        self.project = new_project()
        self.history = DocumentHistory(self.project)
        self._stage_geometry_pending = False
        self.path: Path | None = None
        self.dirty = False
        self.allow_close = False
        self.selected_clip: str | None = None
        self._copied_clips: tuple[_CopiedClip, ...] = ()
        self._missing_video_ids: set[str] = set()
        self._assistant_commands: dict[str, QAction] = {}
        self.frame = 0
        self.reference_frame = 0
        self.reference_time = 0.0
        self.job: FileJob | None = None
        self.progress_dialog: QProgressDialog | None = None
        self.playback_dialogs: set[PlaybackDialog] = set()
        self.map_dialogs: set[QDialog] = set()
        self.hardware_documents: set[HardwareDocument] = set()

        self.preview_revision = 0
        self.requested = None
        self.preview_error = None
        self.preview_layout = self.history.preview_layout()
        self.preview_assets = deepcopy(self.project.assets)
        self.preview_program: Program | None = None
        self._ai_preview: Program | None = None
        self._ai_preview_layout: Layout | None = None
        self._ai_preview_return: _PreviewReturn | None = None
        self._ai_layout_preview = False
        self._ai_player_preview_row: int | None = None
        self._ai_program_id = None
        self.preview_worker = PreviewWorker(self)
        self.preview_worker.rendered.connect(self._show_preview)
        self.preview_worker.failed.connect(self._preview_failed)
        self.preview_worker.media_missing.connect(self._preview_missing_media)
        self.preview_worker.start()
        self.timer = QTimer(self, interval=8)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

        self._build_workspace()
        self._build_menus()
        self._refresh_programs()
        self._refresh_library()
        self._page_changed(self.pages.currentIndex())
        self._update_title()
        self.statusBar().showMessage("就绪")

    def _build_workspace(self):
        status = QFrame()
        status.setObjectName("projectStatus")
        status.setFixedHeight(44)
        status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        info = QVBoxLayout(status)
        info.setContentsMargins(0, 0, 8, 0)
        info.setSpacing(1)
        brand = QLabel("光序 LUXFLOW")
        brand.setObjectName("projectBrand")
        info.addWidget(brand)
        project = QHBoxLayout()
        project.setSpacing(5)
        self.project_dot = QFrame()
        self.project_dot.setObjectName("projectDot")
        self.project_dot.setFixedSize(8, 8)
        project.addWidget(self.project_dot)
        self.project_label = ElidedLabel()
        self.project_label.setObjectName("projectName")
        self.project_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.project_label.setMinimumWidth(70)
        self.project_label.setMaximumWidth(148)
        project.addWidget(self.project_label, 1)
        info.addLayout(project)
        self.project_count = QLabel()
        self.project_count.setObjectName("projectCount")
        self.project_count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.project_count.setContentsMargins(12, 0, 16, 0)
        self.statusBar().addPermanentWidget(self.project_count)
        self.statusBar().setFixedHeight(30)

        self.workspace_switcher = _Segments(
            ("布灯图", "效果编辑", "播放器设置"),
            ("workspace_layout", "workspace_effects", "workspace_players"),
        )
        self.workspace_switcher.setAccessibleName("工作区切换")
        player_tab = self.workspace_switcher.buttons[PLAYERS_PAGE]
        badge_slot = QHBoxLayout(player_tab)
        badge_slot.setContentsMargins(0, 0, 5, 0)
        badge_slot.addStretch()
        self.pending_badge = QLabel()
        self.pending_badge.setObjectName("pendingBadge")
        self.pending_badge.setFixedHeight(16)
        self.pending_badge.setMinimumWidth(16)
        self.pending_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pending_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.pending_badge.hide()
        badge_slot.addWidget(self.pending_badge, alignment=Qt.AlignmentFlag.AlignVCenter)

        actions = QWidget()
        bar = QHBoxLayout(actions)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(5)
        bar.addWidget(make_button("打开", self.open, icon="folder"))
        bar.addWidget(make_button("保存", self.save, icon="save"))
        export = make_button("导出 TF", self.export_tf_package, primary=True, icon="export")
        export.setMinimumWidth(103)
        bar.addWidget(export)
        self.set_workspace_widgets(status, self.workspace_switcher, actions)

        self.pages = QStackedWidget()
        self.set_client_widget(self.pages)
        self.pages.addWidget(self._build_layout_page())
        self.pages.addWidget(self._build_effects_page())
        self.player_ai_button = make_button("AI 助手", icon="spark")
        self.player_ai_button.setCheckable(True)
        self.player_settings = PlayerSettings(
            self.project.layout, assistant_button=self.player_ai_button,
            show_layout=lambda: self.pages.setCurrentIndex(LAYOUT_PAGE),
        )
        self.player_settings.changed.connect(self._player_settings_changed)
        self.player_settings.devices.currentRowChanged.connect(self.ai_panel.refresh_selection)
        player_page = QWidget()
        player_view = QHBoxLayout(player_page)
        player_view.setContentsMargins(14, 13, 14, 13)
        player_view.setSpacing(12)
        player_view.addWidget(self.player_settings, 1)
        self.players_tabs = QTabWidget()
        self.players_tabs.setFixedWidth(300)
        self.players_tabs.hide()
        self.player_ai_button.toggled.connect(self.players_tabs.setVisible)
        self.player_ai_button.toggled.connect(lambda open_: None if open_ else self.end_ai_preview())
        player_view.addWidget(self.players_tabs)
        self.pages.addWidget(player_page)
        self.workspace_switcher.group.idClicked.connect(self.pages.setCurrentIndex)
        self.pages.currentChanged.connect(self.workspace_switcher.activate)
        self.pages.currentChanged.connect(self._page_changed)

    def _build_layout_page(self):
        self.layout_editor = LayoutEditor(self.project.layout, on_print=self.show_layout, on_save_as=self.export_map,
                                          show_ports=False)
        self.layout_name = self.layout_editor.name_field
        self.layout_name.editingFinished.connect(self._rename_layout)
        self.layout_editor.changed.connect(self._layout_changed)
        page = QWidget()
        view = QHBoxLayout(page)
        view.setContentsMargins(6, 5, 14, 5)
        view.setSpacing(4)
        view.addWidget(self.layout_editor, 1)
        side = QVBoxLayout()
        side.setContentsMargins(0, 8, 0, 8)
        view.addLayout(side)
        self.layout_tabs = QTabWidget()
        self.layout_tabs.setFixedWidth(320)
        self.layout_tabs.addTab(self.layout_editor.port_panel, "端口布线")
        self.layout_tabs.currentChanged.connect(lambda index: self.end_ai_preview() if index == 0 else None)
        side.addWidget(self.layout_tabs)
        return page

    def _build_effects_page(self):
        page = QWidget()
        columns = QHBoxLayout(page)
        columns.setContentsMargins(14, 13, 14, 13)
        columns.setSpacing(12)
        self.effect_sidebar = self._build_sidebar()
        columns.addWidget(self.effect_sidebar)
        workspace = QSplitter(Qt.Orientation.Vertical)
        workspace.setChildrenCollapsible(False)
        workspace.setHandleWidth(12)
        workspace.addWidget(self._build_preview())
        workspace.addWidget(self._build_timeline_panel())
        workspace.setStretchFactor(0, 1)
        workspace.setStretchFactor(1, 0)
        workspace.setSizes([425, 364])
        columns.addWidget(workspace, 1)
        self.details_tabs = QTabWidget()
        self.details_tabs.setFixedWidth(300)
        self.details_tabs.addTab(self._build_details(), tool_icon("choose_group"), "片段属性")
        self.ai_panel = AssistantPanel(self)
        self.layout_editor.canvas.selected.connect(self.ai_panel.refresh_selection)
        self._ai_tabs = self.details_tabs
        self.details_tabs.addTab(self.ai_panel, tool_icon("spark"), "AI 助手")
        self.details_tabs.currentChanged.connect(lambda index: self.end_ai_preview() if index == 0 else None)
        columns.addWidget(self.details_tabs)
        return page

    def _build_preview(self):
        preview = QFrame()
        preview.setObjectName("panel")
        view = QVBoxLayout(preview)
        view.setContentsMargins(12, 1, 12, 6)
        view.setSpacing(3)
        left, right = QWidget(), QWidget()
        stage = QHBoxLayout(left)
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(6)
        stage.addWidget(heading("舞台预览"))
        self.stage_program = ElidedLabel()
        self.stage_program.setObjectName("secondary")
        self.stage_program.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        stage.addWidget(self.stage_program, 1)
        self.group_warning = make_button("● 映射完整", self._show_group_issues)
        self.group_warning.setProperty("role", "status")
        stage.addWidget(self.group_warning)

        self.preview_canvas = LayoutCanvas(self.project.layout, read_only=True, stage=True)
        actions = QHBoxLayout(right)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(5)
        self.glow_button = make_button("光晕")
        self.glow_button.setObjectName("stageGlow")
        self.glow_button.setCheckable(True)
        self.glow_button.setChecked(True)
        self.glow_button.toggled.connect(self.preview_canvas.set_glow)
        actions.addWidget(self.glow_button)
        self.selected_group_button = make_button("隔离分组")
        self.selected_group_button.setObjectName("selectedGroupPreview")
        self.selected_group_button.setCheckable(True)
        self.selected_group_button.toggled.connect(self._sync_preview_filter)
        actions.addWidget(self.selected_group_button)
        actions.addWidget(make_button("导入布灯图", self.import_layout, icon="folder"))
        for button in (self.glow_button, self.selected_group_button):
            button.setProperty("role", "quiet")
        toolbar = WrappingToolbar(left, right)
        toolbar.setObjectName("stageToolbar")
        view.addWidget(toolbar)
        view.addWidget(self.preview_canvas, 1)
        hud = QVBoxLayout(self.preview_canvas)
        hud.setContentsMargins(10, 9, 10, 0)
        self.layout_summary = ElidedLabel()
        self.layout_summary.setObjectName("stageSummary")
        self.layout_summary.setMargin(7)
        self.layout_summary.setFixedHeight(24)
        self.layout_summary.setMaximumWidth(285)
        self.layout_summary.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        hud.addWidget(self.layout_summary, alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        hud.addStretch()
        view.addWidget(self._build_transport())
        return preview

    def _page_changed(self, index: int) -> None:
        self.end_ai_preview()
        if index in (LAYOUT_PAGE, EFFECTS_PAGE, PLAYERS_PAGE):
            tabs = (self.layout_tabs, self.details_tabs, self.players_tabs)[index]
            if tabs is not self._ai_tabs:
                previous = self._ai_tabs
                selected = previous.currentWidget() is self.ai_panel
                if previous is self.players_tabs:
                    selected = self.player_ai_button.isChecked()
                with QSignalBlocker(previous), QSignalBlocker(tabs):
                    previous.removeTab(previous.indexOf(self.ai_panel))
                    tabs.addTab(self.ai_panel, tool_icon("spark"), "AI 助手")
                    if selected:
                        tabs.setCurrentWidget(self.ai_panel)
                self._ai_tabs = tabs
                if index == PLAYERS_PAGE:
                    self.player_ai_button.setChecked(selected)
            self.ai_panel.refresh_selection()
        if index == EFFECTS_PAGE:
            if self._stage_geometry_pending:
                self.preview_canvas.refresh_geometry()
                self._stage_geometry_pending = False
            self._request_preview()
        else:
            self._pause()

    def _build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("panel")
        sidebar.setFixedWidth(204)
        view = QVBoxLayout(sidebar)
        view.setContentsMargins(10, 9, 10, 10)
        view.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(heading("节目"), 1)
        add_program = make_button("", self.add_program, icon="plus")
        add_program.setAccessibleName("新建节目")
        add_program.setToolTip("新建节目")
        row.addWidget(add_program)
        program_options = QMenu(sidebar)
        self._menu_action(program_options, "复制节目", self.copy_program)
        self._menu_action(program_options, "重命名", self.rename_program)
        self._menu_action(program_options, "上移", lambda: self.move_program(-1))
        self._menu_action(program_options, "下移", lambda: self.move_program(1))
        program_options.addSeparator()
        self._menu_action(program_options, "删除节目", self.delete_program, ai_id="delete_program_dialog")
        options_button = make_button("···")
        options_button.setMenu(program_options)
        row.addWidget(options_button)
        view.addLayout(row)

        self.program_list = _editor_list("program")
        self.program_list.currentItemChanged.connect(lambda *_: self._switch_program())
        self.program_list.itemDoubleClicked.connect(lambda _item: self.rename_program())
        view.addWidget(self.program_list)

        view.addWidget(_divider())
        view.addWidget(heading("素材库"))
        self.library_switcher = _Segments(("预设", "视频", "自定义"))
        view.addWidget(self.library_switcher)
        self._build_library(view)
        view.addWidget(_divider())
        self.active_track = ElidedLabel()
        self.active_track.setObjectName("secondary")
        view.addWidget(self.active_track)
        return sidebar

    def _program_fields(self):
        program_fields = QHBoxLayout()
        program_fields.setSpacing(6)
        self.fps_field = QSpinBox()
        self.fps_field.setRange(1, 60)
        self.fps_field.setSuffix(" fps")
        self.fps_field.setKeyboardTracking(False)
        self.fps_field.valueChanged.connect(self._program_settings)
        self.duration_field = self._seconds_field(1, MAX_DURATION_MS)
        self.duration_field.valueChanged.connect(self._program_settings)
        for label, unit, field in (("帧率", "fps", self.fps_field), ("时长", "秒", self.duration_field)):
            field.setObjectName("programNumber")
            field.setAccessibleName(f"{label} ({unit})")
            field.setAlignment(Qt.AlignmentFlag.AlignRight)
            field.setMinimumWidth(65 if field is self.fps_field else 87)
            caption = hint(label)
            caption.setBuddy(field)
            program_fields.addWidget(caption)
            program_fields.addWidget(field)
        return program_fields

    def _build_library(self, view):
        self.library_tabs = QStackedWidget()
        self.library_switcher.group.idClicked.connect(self._switch_library)
        self.library_tabs.currentChanged.connect(self._sync_library_tab)
        self.effect_list = _editor_list("effect")
        self.effect_list.itemDoubleClicked.connect(lambda _item: self.insert_effect())
        self.effect_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.effect_list.customContextMenuRequested.connect(self._preset_menu)
        effect_panel = QWidget()
        effect_view = QVBoxLayout(effect_panel)
        effect_view.setContentsMargins(0, 0, 0, 0)
        effect_view.setSpacing(6)
        self.empty_presets = hint("保存灯效预设或应用 AI 自定义灯效后，会显示在这里。")
        self.empty_presets.hide()
        effect_view.addWidget(self.empty_presets)
        effect_view.addWidget(self.effect_list, 1)
        effect_view.addLayout(self._clip_buttons("添加到轨道", self.insert_effect))
        self.library_tabs.addWidget(effect_panel)
        self.asset_list = _editor_list("video")
        self.asset_list.itemDoubleClicked.connect(lambda _item: self.insert_video())
        asset_panel = QWidget()
        asset_view = QVBoxLayout(asset_panel)
        asset_view.setContentsMargins(0, 0, 0, 0)
        asset_view.setSpacing(6)
        asset_view.addWidget(self.asset_list, 1)
        self.asset_path_label = ElidedLabel()
        self.asset_path_label.setObjectName("secondary")
        self.asset_path_label.setAccessibleName("所选视频的文件路径")
        asset_view.addWidget(self.asset_path_label)
        asset_tools = QHBoxLayout()
        import_video = make_button("导入视频…", self.import_video)
        import_video.setToolTip("引用原视频文件的路径")
        asset_tools.addWidget(import_video, 1)
        self.relink_video_button = make_button("重新定位…", self.relink_video)
        self.relink_video_button.setToolTip("为所选素材指定新的视频文件路径")
        asset_tools.addWidget(self.relink_video_button)
        self.delete_video_button = make_button("删除素材", self.delete_video)
        self.delete_video_button.setProperty("role", "danger")
        asset_view.addLayout(asset_tools)
        clip_tools = self._clip_buttons("添加视频", self.insert_video)
        asset_view.addLayout(clip_tools)
        asset_view.addWidget(self.delete_video_button)
        self.asset_list.currentItemChanged.connect(lambda *_: self._refresh_video_controls())
        self.library_tabs.addWidget(asset_panel)
        view.addWidget(self.library_tabs, 1)

    def _switch_library(self, index: int) -> None:
        self.library_tabs.setCurrentIndex(1 if index == 1 else 0)
        self._filter_effect_list(index == 2)

    def _sync_library_tab(self, page: int) -> None:
        custom = self.library_switcher.group.checkedId() == 2
        self.library_switcher.activate(1 if page == 1 else 2 if custom else 0)
        if page == 0:
            self._filter_effect_list(custom)

    def _filter_effect_list(self, custom: bool) -> None:
        first = None
        for row in range(self.effect_list.count()):
            item = self.effect_list.item(row)
            item.setHidden((item.data(USER_DATA)[0] == "preset") != custom)
            if first is None and not item.isHidden():
                first = item
        current = self.effect_list.currentItem()
        if current is None or current.isHidden():
            self.effect_list.setCurrentItem(first)
        self.empty_presets.setVisible(custom and first is None)

    @staticmethod
    def _clip_buttons(label, add_clip):
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(make_button(label, add_clip, primary=True), 1)
        overlay = make_button("叠加", lambda: add_clip(overlay=True))
        overlay.setToolTip("在播放头位置向当前分组叠加这个片段")
        row.addWidget(overlay)
        return row

    def _build_transport(self):
        transport = QWidget()
        row = QHBoxLayout(transport)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(_transport_button("first_frame", "回到起点", self._rewind))
        row.addWidget(_transport_button("previous_frame", "上一帧", lambda: self._step_frame(-1)))
        self.play_button = make_button("播放", self.toggle_play, primary=True)
        self.play_button.setIcon(tool_icon("play", dark=True))
        self.play_button.setIconSize(QSize(14, 14))
        self.play_button.setMinimumWidth(61)
        row.addWidget(self.play_button)
        row.addWidget(_transport_button("next_frame", "下一帧", lambda: self._step_frame(1)))
        self.loop = QCheckBox("循环")
        row.addWidget(self.loop)
        row.addSpacing(5)
        self.timecode = QLabel()
        self.timecode.setObjectName("timecode")
        row.addWidget(self.timecode)
        self.stage_hud = ElidedLabel("FRAME 0000 · 30 FPS")
        self.stage_hud.setObjectName("stageHud")
        self.stage_hud.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.stage_hud.setMaximumWidth(175)
        row.addWidget(self.stage_hud, 1)
        row.addStretch()
        fit = _transport_button("fit", "适应画布", lambda: self.preview_canvas.fit())
        row.addWidget(fit)
        return transport

    def _build_timeline_panel(self):
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setMinimumHeight(220)
        view = QVBoxLayout(panel)
        view.setContentsMargins(1, 1, 1, 7)
        view.setSpacing(0)
        left, right = QWidget(), QWidget()
        header = QHBoxLayout(left)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(9)
        header.addWidget(heading("时间轴"))
        header.addLayout(self._program_fields())
        header.addStretch()
        zoom_controls = QHBoxLayout(right)
        zoom_controls.setContentsMargins(0, 0, 0, 0)
        zoom_controls.setSpacing(6)
        zoom = QSlider(Qt.Orientation.Horizontal)
        zoom.setRange(Timeline.ZOOM_MIN, Timeline.ZOOM_MAX)
        zoom.setValue(Timeline.DEFAULT_ZOOM)
        zoom.setFixedWidth(65)
        zoom.setToolTip("调整时间轴缩放比例，也可在轨道上按 Ctrl+滚轮")
        zoom_out = make_button("−", lambda: zoom.setValue(int(zoom.value() / 1.2)))
        zoom_out.setToolTip("缩小时间轴")
        zoom_in = make_button("＋", lambda: zoom.setValue(round(zoom.value() * 1.2)))
        zoom_in.setToolTip("放大时间轴")
        zoom_controls.addWidget(zoom_out)
        zoom_controls.addWidget(zoom)
        zoom_controls.addWidget(zoom_in)
        zoom_controls.addWidget(make_button("适应", self._fit_timeline, icon="fit"))
        toolbar = WrappingToolbar(left, right)
        toolbar.setObjectName("timelineToolbar")
        view.addWidget(toolbar)
        self.timeline = Timeline()
        self.timeline.clip_selected.connect(self._clip_selected)
        self.timeline.selection_changed.connect(self._clip_selected)
        self.timeline.seek_requested.connect(self._seek)
        self.timeline.clip_start_requested.connect(self._seek_clip_start)
        self.timeline.edit_requested.connect(self._timeline_edit)
        self.timeline.batch_move_requested.connect(self._move_selected_clips)
        self.timeline.delete_requested.connect(self.delete_clip)
        self.timeline.copy_requested.connect(self.copy_clip)
        self.timeline.paste_requested.connect(self.paste_clip)
        self.timeline.preview_filter_changed.connect(self._sync_preview_filter)
        zoom.valueChanged.connect(self.timeline.set_zoom)
        self.timeline.zoom_changed.connect(zoom.setValue)
        self.timeline_scroll = QScrollArea()
        self.timeline_scroll.setObjectName("timelineScroll")
        self.timeline_scroll.setWidgetResizable(True)
        self.timeline_scroll.setWidget(self.timeline)
        horizontal = self.timeline_scroll.horizontalScrollBar()
        vertical = self.timeline_scroll.verticalScrollBar()

        def sync_viewport(_value):
            self.timeline.set_viewport_origin(horizontal.value(), vertical.value())

        horizontal.valueChanged.connect(sync_viewport)
        vertical.valueChanged.connect(sync_viewport)
        self.timeline.reveal_lane_requested.connect(self._ensure_lane_visible)
        view.addWidget(self.timeline_scroll, 1)
        keys = hint("Ctrl + 滚轮缩放   ·   拖边缘裁剪   ·   S 隔离分组")
        keys.setContentsMargins(12, 4, 12, 0)
        view.addWidget(keys)
        return panel

    def _fit_timeline(self):
        if self.timeline.program is not None:
            width = self.timeline_scroll.viewport().width() - Timeline.GUTTER - 24
            zoom = round(1000 * width / self.timeline.program.duration_ms)
            zoom = min(Timeline.ZOOM_MAX, max(Timeline.ZOOM_MIN, zoom))
            self.timeline.set_zoom(zoom)
            self.timeline.zoom_changed.emit(zoom)
            self.timeline_scroll.horizontalScrollBar().setValue(0)

    def _build_details(self):
        panel = QFrame()
        panel.setObjectName("panel")
        view = QVBoxLayout(panel)
        view.setContentsMargins(1, 7, 1, 1)
        view.setSpacing(7)
        self.details_scroll = QScrollArea()
        self.details_scroll.setObjectName("flatScroll")
        self.details_scroll.viewport().setObjectName("scrollViewport")
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.addWidget(self.details_scroll, 1)
        return panel

    def _build_menus(self):
        file = self.menuBar().addMenu("文件")
        self._menu_action(file, "新建工程", self.new, QKeySequence.StandardKey.New, ai_id="new_project")
        self._menu_action(file, "从模板新建汽车底盘工程", self.new_chassis)
        self._menu_action(file, "打开文件…", self.open, QKeySequence.StandardKey.Open, ai_id="open_file")
        self._menu_action(file, "新建独立布灯图…", self.new_hardware_document, ai_id="new_map")
        self._menu_action(file, "导入布灯图到工程…", self.import_layout, ai_id="import_map")
        file.addSeparator()
        self._menu_action(file, "保存工程", self.save, QKeySequence.StandardKey.Save, ai_id="save_project")
        self._menu_action(file, "工程另存为…", self.save_as, QKeySequence.StandardKey.SaveAs, ai_id="save_project_as")
        self._menu_action(file, "收集工程和素材…", self.collect_project_media, ai_id="collect_media")
        self._menu_action(file, "重命名工程…", self.rename_project, ai_id="rename_project_dialog")
        file.addSeparator()
        self._menu_action(file, "导入视频…", self.import_video, "Ctrl+I", ai_id="import_video")
        self._menu_action(file, "查看／打印布灯图…", self.show_layout, ai_id="print_layout")
        self._menu_action(file, "导出布灯图…", self.export_map, ai_id="export_map")
        self._menu_action(file, "导出当前节目到 TF…", self.export_tf_current, ai_id="export_current_tf")
        self._menu_action(file, "导出 TF 节目包…", self.export_tf_package, ai_id="export_package_tf")
        file.addSeparator()
        self._menu_action(file, "退出", self.close, QKeySequence.StandardKey.Quit)
        edit = self.menuBar().addMenu("编辑")
        self.undo_action = self._menu_action(edit, "撤销", self.undo, ai_id="undo")
        self.redo_action = self._menu_action(edit, "重做", self.redo, ai_id="redo")
        self.undo_action.setShortcuts(QKeySequence.StandardKey.Undo)
        self.redo_action.setShortcuts(QKeySequence.StandardKey.Redo)
        program = self.menuBar().addMenu("节目")
        self.program_menu = program
        self._menu_action(program, "新建节目", self.add_program)
        self._menu_action(program, "复制节目", self.copy_program, ai_id="duplicate_current_program")
        self._menu_action(program, "重命名节目…", self.rename_program, ai_id="rename_program_dialog")
        self._menu_action(program, "上移节目", lambda: self.move_program(-1), ai_id="move_program_up")
        self._menu_action(program, "下移节目", lambda: self.move_program(1), ai_id="move_program_down")
        self._menu_action(program, "批量修改灯位分组…", self.edit_group_mapping, ai_id="group_mapping_dialog")
        program.addSeparator()
        self._menu_action(program, "选中相同效果片段", self.select_matching_effect_clips, ai_id="select_matching_effect_clips")
        self._menu_action(program, "选中同联动组", self.select_effect_group, ai_id="select_effect_group")
        self._menu_action(program, "将所选片段编为联动组", self.group_effect_clips, ai_id="group_effect_clips")
        self._menu_action(program, "解除所选片段联动", self.ungroup_effect_clips, ai_id="ungroup_effect_clips")
        program.addSeparator()
        self._menu_action(program, "删除所选片段", self.delete_clip)
        self._menu_action(program, "保存所选效果为预设…", self.save_preset, ai_id="save_preset_dialog")

    def _menu_action(self, menu, label: str, callback, shortcut=None, *, ai_id=None):
        action = QAction(label, menu)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda _checked=False: callback())
        menu.addAction(action)
        if ai_id is not None:
            self._assistant_commands[ai_id] = action
        return action

    def _ai_commands(self) -> dict[str, str]:
        commands = {key: action.text() for key, action in self._assistant_commands.items()}
        commands.update({key: action.statusTip() for key, action in self.layout_editor.assistant_actions.items()})
        commands.update({f"view_{name}": label for name, label in zip(
            ("layout", "effects", "players"), ("切换到布灯图", "切换到效果编辑", "切换到播放器设置"))})
        commands.update({f"view_p{index}": f"打开节目「{program.name}」"
                         for index, program in enumerate(self.project.programs, 1)})
        commands.update(select_lights="在布灯图选中指定灯珠", select_clips="选中指定节目片段", seek_ms="跳转时间轴",
                        play="播放当前节目", pause="暂停当前节目", fit_stage="适应舞台画布")
        return commands

    def ai_run_command(self, command: str, argument=None) -> bool:
        if self.job is not None:
            return False
        views = {"view_layout": LAYOUT_PAGE, "view_effects": EFFECTS_PAGE, "view_players": PLAYERS_PAGE}
        if command in views:
            self.pages.setCurrentIndex(views[command])
            return True
        if command.startswith("view_p") and command[6:].isascii() and command[6:].isdigit():
            index = int(command[6:]) - 1
            if not 0 <= index < len(self.project.programs):
                return False
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            self.program_list.setCurrentRow(index)
            return True
        if action := self.layout_editor.assistant_actions.get(command):
            self.pages.setCurrentIndex(LAYOUT_PAGE)
            action.trigger()
            return True
        if command == "select_lights":
            self.pages.setCurrentIndex(LAYOUT_PAGE)
            self.layout_editor.canvas.select(argument)
            return True
        if command in ("select_clips", "seek_ms", "play", "pause", "fit_stage"):
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            if command == "select_clips":
                self._clip_selected(argument[0], argument)
            elif command == "seek_ms":
                self._seek(argument)
                self._ensure_time_visible(argument)
            elif command == "play" and not self.timer.isActive():
                self.toggle_play()
            elif command == "pause":
                self._pause()
            elif command == "fit_stage":
                self.preview_canvas.fit()
            return True
        action = self._assistant_commands.get(command)
        if action is None or not action.isEnabled():
            return False
        action.trigger()
        return True

    @staticmethod
    def _seconds_field(min_ms=0, max_ms=MAX_DURATION_MS):
        field = QDoubleSpinBox()
        field.setDecimals(3)
        field.setRange(min_ms / 1000, max_ms / 1000)
        field.setSingleStep(0.1)
        field.setSuffix(" 秒")
        field.setKeyboardTracking(False)
        return field

    def _current_program(self) -> Program:
        item = self.program_list.currentItem()
        program_id = item.data(USER_DATA) if item is not None else self.project.programs[0].id
        return next(program for program in self.project.programs if program.id == program_id)

    def _current_clip(self) -> Clip | None:
        return next((clip for clip in self._current_program().clips if clip.id == self.selected_clip), None)

    @staticmethod
    def _program_metadata(item: QListWidgetItem, program: Program) -> None:
        duration = time_label(program.duration_ms)
        item.setData(ITEM_DETAIL, f"{duration[:-4] if program.duration_ms % 1000 == 0 else duration} · {program.fps} fps")
        item.setToolTip(f"{program.name} · {program.fps} 帧/秒 · {program.duration_ms / 1000:g} 秒")

    def _refresh_programs(self, program_id: str | None = None):
        with QSignalBlocker(self.program_list):
            self.program_list.clear()
            selected_row = 0
            for row, program in enumerate(self.project.programs):
                item = QListWidgetItem(program.name)
                item.setData(USER_DATA, program.id)
                self._program_metadata(item, program)
                self.program_list.addItem(item)
                if program.id == program_id:
                    selected_row = row
            self.program_list.setCurrentRow(selected_row)
        visible_rows = min(4, max(2, self.program_list.count()))
        self.program_list.setFixedHeight(visible_rows * self.program_list.itemDelegate().height + 2)
        self._switch_program()

    def _switch_program(self):
        program = self._current_program()
        if program.id != self._ai_program_id:
            self.ai_panel.invalidate("当前节目已切换，请重新生成。")
            self._ai_program_id = program.id
        self._pause()
        self.selected_clip = None
        self.frame = 0
        self._sync_program_settings(program)
        self._refresh_timeline()
        self._rebuild_details()
        self._refresh_preview(program=program)
        self._set_frame(0)

    def _sync_program_settings(self, program: Program):
        with QSignalBlocker(self.fps_field), QSignalBlocker(self.duration_field):
            self.fps_field.setValue(program.fps)
            self.duration_field.setMaximum(max(MAX_DURATION_MS, program.duration_ms) / 1000)
            self.duration_field.setValue(program.duration_ms / 1000)

    def _program_settings(self, _value):
        program = self._current_program()
        fps = self.fps_field.value()
        duration = round(self.duration_field.value() * 1000)
        if (fps, duration) == (program.fps, program.duration_ms):
            return
        minimum = max((clip.start_ms + 1 if clip.until_end else clip.end_ms for clip in program.clips), default=0)
        if duration < minimum:
            self._sync_program_settings(program)
            self.statusBar().showMessage("节目时长须覆盖所有片段。", 4500)
            return
        self._pause()
        position_ms = frame_time_ms(self.frame, program.fps)
        if duration < program.duration_ms:
            for clip in program.clips:
                if clip.until_end:
                    self._limit_clip_fades(clip, clip.duration_in(duration))
        program.fps, program.duration_ms = fps, duration
        self._program_metadata(self.program_list.currentItem(), program)
        self._mark_dirty()
        self._refresh_timeline()
        self._rebuild_details()
        self._refresh_preview(program=program, request=False)
        self._set_frame(frame_at_time(position_ms, fps))

    def add_program(self):
        names = {program.name for program in self.project.programs}
        i = 1
        while f"节目 {i}" in names:
            i += 1
        program = Program(id=new_id(), name=f"节目 {i}", duration_ms=10_000, fps=30)
        self.project.programs.append(program)
        self._mark_dirty()
        self._refresh_programs(program.id)

    def copy_program(self):
        original = self._current_program()
        copy = deepcopy(original)
        copy.id = new_id()
        names = {program.name for program in self.project.programs}
        copy.name = f"{original.name} 副本"
        i = 2
        while copy.name in names:
            copy.name = f"{original.name} 副本 {i}"
            i += 1
        self.project.programs.insert(self.project.programs.index(original) + 1, copy)
        self._mark_dirty()
        self._refresh_programs(copy.id)

    def rename_program(self):
        program = self._current_program()
        name = self._prompt_text("重命名节目", "节目名称", program.name)
        if name and name != program.name:
            program.name = name
            item = self.program_list.currentItem()
            item.setText(program.name)
            self._program_metadata(item, program)
            self._mark_dirty()

    def move_program(self, offset: int):
        program = self._current_program()
        row = self.project.programs.index(program)
        new_row = row + offset
        if 0 <= new_row < len(self.project.programs):
            self.project.programs[row], self.project.programs[new_row] = self.project.programs[new_row], program
            self._mark_dirty()
            self._refresh_programs(program.id)

    def delete_program(self):
        if len(self.project.programs) == 1:
            self.statusBar().showMessage("工程至少需要一个节目。", 4000)
            return
        program = self._current_program()
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        if QMessageBox.question(self, "删除节目", f"删除「{program.name}」及其中的片段？", buttons) != QMessageBox.StandardButton.Yes:
            return
        row = self.project.programs.index(program)
        self.project.programs.remove(program)
        self._mark_dirty()
        self._refresh_programs(self.project.programs[max(0, row - 1)].id)

    def _refresh_library(self, asset_id: str | None = None, *, preset_id: str | None = None):
        old_effect = self.effect_list.currentItem()
        if preset_id is not None:
            selected_effect = ("preset", preset_id)
        else:
            selected_effect = old_effect.data(USER_DATA) if old_effect else ("effect", next(iter(EFFECTS)))
        old_asset = self.asset_list.currentItem()
        selected_asset = asset_id if asset_id is not None else (old_asset.data(USER_DATA) if old_asset else None)
        self.effect_list.clear()
        for effect in dict.fromkeys((*EFFECT_LOOK, *EFFECTS)):
            label = EFFECTS[effect]
            item = QListWidgetItem(label)
            item.setData(USER_DATA, ("effect", effect))
            description, colors = EFFECT_LOOK.get(effect, ("", ("#aef6da", "#354968")))
            item.setData(ITEM_DETAIL, description)
            item.setData(ITEM_COLORS, colors)
            item.setToolTip(f"{label} · {description}")
            self.effect_list.addItem(item)
        for preset in self.project.presets:
            custom = preset.effect == PROCEDURAL
            item = QListWidgetItem(f"{'自定义' if custom else '预设'} · {preset.name}")
            item.setData(USER_DATA, ("preset", preset.id))
            _, colors = EFFECT_LOOK.get(preset.effect, ("", ("#aef6da", "#354968")))
            if main := preset.params.get("color"):
                colors = (main, preset.params.get("color2", main))
            item.setData(ITEM_DETAIL, "工程灯效程序" if custom else f"{EFFECTS.get(preset.effect, preset.effect)}效果预设")
            item.setData(ITEM_COLORS, colors)
            item.setToolTip(preset.name)
            self.effect_list.addItem(item)
        self._missing_video_ids = {asset.id for asset in self.project.assets if not _video_file_available(asset)}
        self.asset_list.clear()
        for asset in self.project.assets:
            item = QListWidgetItem(asset.name)
            item.setData(USER_DATA, asset.id)
            missing = asset.id in self._missing_video_ids
            duration = time_label(asset.duration_ms)
            item.setData(ITEM_DETAIL, (f"{asset.width}×{asset.height}", "文件缺失" if missing else duration))
            item.setData(ITEM_MISSING, missing)
            location = str(asset.path) if asset.path is not None else "未指定文件路径"
            if missing:
                location = f"文件缺失，可重新定位\n{location}"
            elif asset.embedded:
                location = "旧工程内嵌视频，保存时会提取到工程旁"
            item.setToolTip(f"{asset.width} × {asset.height}  ·  {duration}\n{location}")
            self.asset_list.addItem(item)
        if self.library_tabs.currentIndex() == 0:
            if preset_id is not None:
                self.library_switcher.activate(2)
            self._filter_effect_list(self.library_switcher.group.checkedId() == 2)
        for widget, identifier in ((self.effect_list, selected_effect), (self.asset_list, selected_asset)):
            visible = [widget.item(row) for row in range(widget.count()) if not widget.item(row).isHidden()]
            if visible:
                widget.setCurrentItem(next((item for item in visible if item.data(USER_DATA) == identifier), visible[0]))
        self._refresh_video_controls()

    def _selected_video(self) -> Asset | None:
        item = self.asset_list.currentItem()
        if item is None:
            return None
        asset_id = item.data(USER_DATA)
        return next((asset for asset in self.project.assets if asset.id == asset_id), None)

    def _refresh_video_controls(self) -> None:
        asset = self._selected_video()
        self.delete_video_button.setEnabled(asset is not None)
        self.relink_video_button.setEnabled(asset is not None)
        if asset is None:
            path = ""
        elif asset.embedded and asset.id not in self._missing_video_ids:
            path = "旧工程内嵌视频，保存时提取"
        else:
            path = str(asset.path) if asset.path is not None else "未指定文件路径"
        self.asset_path_label.setText(path)
        self.asset_path_label.setToolTip(path)
        self.asset_path_label.setVisible(asset is not None)

    def insert_effect(self, *, overlay=False):
        item = self.effect_list.currentItem()
        if item is None:
            return
        kind, effect_id = item.data(USER_DATA)
        if kind == "effect":
            self._insert_clip(name=EFFECTS[effect_id], kind="effect", source=effect_id,
                              params=effect_defaults(effect_id), overlay=overlay)
            return
        preset = next(preset for preset in self.project.presets if preset.id == effect_id)
        self._insert_clip(name=preset.name, kind="effect", source=preset.effect,
                          params=deepcopy(preset.params), overlay=overlay)

    def insert_video(self, *, overlay=False):
        asset = self._selected_video()
        if asset is None:
            self.statusBar().showMessage("请先导入视频。", 4000)
            return
        if not _video_file_available(asset):
            self._refresh_library(asset.id)
            self._refresh_timeline()
            self._rebuild_details()
            self.statusBar().showMessage(f"视频「{asset.name}」文件缺失，请在素材库中重新定位。", 6500)
            return
        self._insert_clip(name=asset.name, kind="video", source=asset.id, params=video_defaults(),
                          length=asset.duration_ms, overlay=overlay)

    def _insert_clip(self, *, name: str, kind: str, source: str, params: dict, length=3000, overlay=False):
        program = self._current_program()
        lane = self.timeline.selected_lane
        if lane is None or not lane.available:
            self.statusBar().showMessage("请先在时间轴中选择一个灯位分组。", 4500)
            return
        fill = params.get("pixel_fill")
        requires_wiring = (valid_pixel_fill(fill) and fill.get("basis", "wiring") == "wiring"
                           or source == PROCEDURAL and validate_parameters(params).uses_wiring)
        if kind == "effect" and requires_wiring and not can_fill_pixels(pixel_group_status(self.project.layout), [lane.group]):
            self.statusBar().showMessage("此效果要求目标灯珠有完整且不重复的接线地址。", 4500)
            return
        start_ms = frame_time_ms(self.frame, program.fps)
        if not overlay and overlapping_clips(program, None, [lane.group], start_ms, 1):
            self.statusBar().showMessage("此分组已有片段。可选择空白时间段，或点击「叠加」。", 4500)
            return
        end_ms = program.duration_ms
        if not overlay:
            end_ms = min((clip.start_ms for clip in program.clips
                          if lane.group in clip.target_groups and clip.start_ms > start_ms), default=end_ms)
        duration_ms = min(length, end_ms - start_ms)
        # Legacy all-lights clips form the backdrop beneath per-group clips.
        layer = max(occupied_layers(program, [], start_ms, duration_ms), default=0)
        if overlay:
            try:
                layer = overlay_layer(occupied_layers(program, [lane.group], start_ms, duration_ms), layer)
            except ValueError as error:
                self.statusBar().showMessage(str(error), 4500)
                return
        clip = Clip(
            id=new_id(), name=name, kind=kind, source=source, track=layer, start_ms=start_ms,
            duration_ms=duration_ms, params=params, target_groups=[lane.group], blend="add" if overlay else "normal",
        )
        program.clips.append(clip)
        self.selected_clip = clip.id
        program.track_count = max(program.track_count, layer + 1)
        self._clips_changed(refresh_details=True)
        self._ensure_lane_visible(self.timeline.active_lane)

    def _refresh_timeline(self):
        program = self._playback_program()
        self.stage_program.setText(program.name)
        self.stage_program.setToolTip(program.name)
        layout = self._ai_preview_layout if self._ai_preview_layout is not None else self.project.layout
        counts = Counter(point.group for point in layout.points)
        issues = self._refresh_layout_summary(len(counts))
        flagged = {clip.id for owner, clip, _ in issues if owner.id == program.id}
        flagged.update(clip.id for clip in program.clips
                       if clip.kind == "video" and clip.source in self._missing_video_ids)
        selected = None if self.ai_previewing else self.selected_clip
        self.timeline.set_program(program, selected, list(counts), flagged, group_counts=counts)
        self._sync_preview_filter()
        self.ai_panel.refresh_selection()

    def _refresh_layout_summary(self, group_count: int | None = None):
        layout = self._ai_preview_layout if self._ai_preview_layout is not None else self.project.layout
        if group_count is None:
            group_count = len({point.group for point in layout.points})
        text = f"{layout.name} · {len(layout.points):,} 颗 · {group_count} 分组"
        self.layout_summary.setText(text)
        self.layout_summary.setToolTip(text)
        issues = missing_groups(layout, [self._ai_preview] if self.ai_previewing else self.project.programs)
        set_tone(self.group_warning, "error" if issues else "success")
        self.group_warning.setText(f"● 缺失分组 · {len(issues)}" if issues else "● 映射完整")
        self.group_warning.setToolTip("点击定位缺失分组" if issues else "节目引用的分组都能匹配布灯图")
        return issues

    def _sync_preview_filter(self) -> None:
        lane = self.timeline.selected_lane
        title = f"已选轨道  {group_label(lane.group)}" if lane else "未选中轨道"
        self.active_track.setText(title)
        self.active_track.setToolTip(title)
        if self.ai_previewing:
            self.preview_canvas.set_preview_groups(None)
            return
        groups = self.timeline.solo_groups
        if not groups and self.selected_group_button.isChecked():
            if lane is not None and lane.available:
                groups = {lane.group}
        self.preview_canvas.set_preview_groups(groups or None)

    def _show_group_issues(self):
        issues = missing_groups(self.project.layout, self.project.programs)
        if not issues:
            self.statusBar().showMessage("分组映射完整。", 3500)
            return
        dialog = FramelessDialog(self)
        dialog.setWindowTitle("缺失的灯位分组")
        dialog.resize(580, 300)
        content = QWidget()
        panel = QVBoxLayout(content)
        panel.addWidget(hint("定位片段后，在片段属性中重新选择分组。"))
        entries = QListWidget()
        for program, clip, groups in issues:
            entries.addItem(f"{program.name} / {clip.name} · {'、'.join(map(group_label, groups))}")
        entries.setCurrentRow(0)
        panel.addWidget(entries, 1)
        locate = make_button("定位片段")
        actions = QHBoxLayout()
        remap = make_button("批量修改分组…")
        actions.addWidget(remap)
        actions.addStretch()
        actions.addWidget(locate)
        panel.addLayout(actions)

        def navigate():
            row = entries.currentRow()
            if row >= 0:
                program, clip, groups = issues[row]
                self.pages.setCurrentIndex(EFFECTS_PAGE)
                self._refresh_programs(program.id)
                self._clip_selected(clip.id)
                self._seek_clip_start(clip)
                missing_lane = next(i for i, lane in enumerate(self.timeline.lanes) if lane.group == groups[0])
                self.timeline.set_lane(missing_lane)
                self._ensure_lane_visible(missing_lane)
                self._ensure_time_visible(clip.start_ms)
                dialog.accept()

        locate.clicked.connect(navigate)
        remap.clicked.connect(dialog.reject)
        remap.clicked.connect(self.edit_group_mapping)
        entries.itemActivated.connect(lambda _item: navigate())
        dialog.set_client_widget(content)
        dialog.exec()

    def edit_group_mapping(self):
        dialog = GroupMappingDialog(self.project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            changes = dialog.changes
            changes.apply()
            self._layout_changed("all")
            self.statusBar().showMessage(
                f"已修改 {len(changes.points):,} 颗灯位和 {len(changes.programs)} 个节目中的 {len(changes.clips)} 个片段。", 6000)
        dialog.deleteLater()

    def _ensure_lane_visible(self, row: int):
        if row < 0:
            return
        y, height = self.timeline.lane_bounds(row)
        scroll = self.timeline_scroll.verticalScrollBar()
        visible = self.timeline_scroll.viewport().height()
        if y < scroll.value() + Timeline.RULER or y + height > scroll.value() + visible:
            scroll.setValue(max(0, y - Timeline.RULER))

    def _clip_selected(self, clip_id, clip_ids=None):
        self.selected_clip = clip_id
        self.timeline.set_selection(clip_id, clip_ids=clip_ids)
        self._rebuild_details()
        self.ai_panel.refresh_selection()

    def _timeline_edit(self, clip_id: str, row: int, start_ms: int, duration_ms: int, source_in_ms: int):
        clip = self._current_clip()
        if clip is None or clip.id != clip_id:
            return
        group = self.timeline.lanes[row].group
        targets = [group] if len(clip.target_groups) == 1 and group is not None else clip.target_groups
        until_end = clip.until_end and start_ms + duration_ms == self._current_program().duration_ms
        self._update_clip(
            clip_id, refresh_details=True, target_groups=targets, start_ms=start_ms,
            duration_ms=clip.duration_ms if until_end else duration_ms, source_in_ms=source_in_ms,
            until_end=until_end,
        )

    def _move_selected_clips(self, lane_delta: int, time_delta_ms: int):
        selected = self.timeline.selected_ids
        if len(selected) < 2 or (lane_delta == 0 and time_delta_ms == 0):
            return
        program = self._current_program()
        try:
            moved = self._move_candidates(program, selected, lane_delta, time_delta_ms)
        except ValueError as error:
            self.statusBar().showMessage(str(error), 5500)
            return
        program.clips[:] = [moved.get(clip.id, clip) for clip in program.clips]
        self.timeline.set_lane(self.timeline.active_lane + lane_delta)
        self._clips_changed(refresh_details=True)
        self._ensure_lane_visible(self.timeline.active_lane)
        self.statusBar().showMessage(f"已移动 {len(moved)} 个片段。", 4500)

    def _move_candidates(self, program: Program, selected: frozenset[str], lane_delta: int,
                         time_delta_ms: int) -> dict[str, Clip]:
        program_end = program.duration_ms
        moved = {}
        for clip in program.clips:
            if clip.id not in selected:
                continue
            groups = clip.target_groups
            if lane_delta:
                if not groups:
                    raise ValueError("旧版全部灯位片段仅支持沿时间轴移动。")
                groups = self._target_groups_for_rows(row + lane_delta for row in self.timeline.lane_rows(clip))
            candidate = replace(clip, start_ms=clip.start_ms + time_delta_ms, target_groups=groups)
            duration = candidate.duration_in(program_end)
            if candidate.start_ms < 0 or duration < 1 or candidate.end_in(program_end) > program_end:
                raise ValueError(f"片段「{clip.name}」超出节目时长，整批保持原位。")
            before = overlapping_clips(program, clip.id, clip.target_groups, clip.start_ms,
                                       clip.duration_in(program_end), layer=clip.track)
            after = overlapping_clips(program, clip.id, groups, candidate.start_ms, duration, layer=clip.track)
            if any(other_id not in selected for other_id, _ in after - before):
                raise ValueError(f"片段「{clip.name}」与目标轨道的同层片段重叠，整批保持原位。")
            self._limit_clip_fades(candidate, duration)
            moved[clip.id] = candidate
        return moved

    def _target_groups_for_rows(self, rows: Iterable[int]) -> list[str]:
        lanes = self.timeline.lanes
        groups = []
        for row in rows:
            if not 0 <= row < len(lanes) or not lanes[row].available:
                raise ValueError("目标轨道不足或含缺失的分组，请选择其他位置。")
            groups.append(lanes[row].group)
        return groups

    def copy_clip(self):
        clips = self._selected_timeline_clips()
        if not clips:
            self.statusBar().showMessage("请先选择要复制的片段。", 4500)
            return
        if len(clips) == 1:
            self._copied_clips = (_CopiedClip(deepcopy(clips[0]), (0,), 0),)
        else:
            projections = [(clip, self.timeline.lane_rows(clip)) for clip in clips]
            first_row = min(row for _, rows in projections for row in rows)
            first_start = min(clip.start_ms for clip in clips)
            self._copied_clips = tuple(
                _CopiedClip(deepcopy(clip), tuple(row - first_row for row in rows), clip.start_ms - first_start)
                for clip, rows in projections
            )
        self.timeline.clipboard_available = True
        self.statusBar().showMessage(f"已复制 {len(clips)} 个片段。选中目标首轨，定位播放头后按 Ctrl+V。", 4500)

    def paste_clip(self, start_ms: int):
        if not self._copied_clips:
            self.statusBar().showMessage("请先复制片段。", 4500)
            return
        lane = self.timeline.selected_lane
        if lane is None or not lane.available:
            self.statusBar().showMessage("请先选择粘贴位置的第一条灯位轨道。", 4500)
            return
        program = self._current_program()
        try:
            pasted = self._paste_candidates(program, start_ms, self.timeline.active_lane)
        except ValueError as error:
            self.statusBar().showMessage(str(error), 5500)
            return
        program.clips.extend(pasted)
        program.track_count = max(program.track_count, max(clip.track for clip in pasted) + 1)
        self.selected_clip = pasted[0].id
        self._clips_changed(refresh_details=False)
        self._clip_selected(self.selected_clip, [clip.id for clip in pasted])
        self._ensure_lane_visible(self.timeline.active_lane)
        self.statusBar().showMessage(f"已粘贴 {len(pasted)} 个片段，起始轨道为「{lane.title}」。", 4500)

    def _paste_candidates(self, program: Program, start_ms: int, first_row: int) -> list[Clip]:
        multiple = len(self._copied_clips) > 1
        program_end = program.duration_ms
        if not multiple:
            start_ms = min(max(0, start_ms), program_end - 1)
        assets = {asset.id for asset in self.project.assets}
        group_counts = Counter(entry.clip.effect_group_id for entry in self._copied_clips if entry.clip.effect_group_id)
        group_ids = {group_id: new_id() for group_id, count in group_counts.items() if count > 1}
        pasted = []
        for entry in self._copied_clips:
            clip = deepcopy(entry.clip)
            clip.id = new_id()
            clip.effect_group_id = group_ids.get(clip.effect_group_id, "")
            clip.target_groups = self._target_groups_for_rows(first_row + offset for offset in entry.row_offsets)
            clip.start_ms = start_ms + entry.time_offset_ms
            if not multiple:
                clip.duration_ms = min(clip.duration_ms, program_end - clip.start_ms)
            duration = clip.duration_in(program_end)
            if clip.start_ms < 0 or duration < 1 or clip.end_in(program_end) > program_end:
                raise ValueError(f"片段「{clip.name}」超出节目时长。请选择更早的粘贴位置。")
            if clip.kind == "video" and clip.source not in assets:
                raise ValueError(f"找不到「{clip.name}」的源视频素材。")

            layers = occupied_layers(program, clip.target_groups, clip.start_ms, duration)
            if clip.track in layers:
                if multiple or clip.blend != "add":
                    raise ValueError(f"轨道的同一层级已有片段，与「{clip.name}」重叠。请选择空白位置粘贴。")
                backdrop = occupied_layers(program, [], clip.start_ms, duration)
                clip.track = overlay_layer(layers | backdrop)
            self._limit_clip_fades(clip, duration)
            pasted.append(clip)
        return pasted

    def delete_clip(self):
        selected = self.timeline.selected_ids
        if not selected:
            return
        program = self._current_program()
        program.clips[:] = [clip for clip in program.clips if clip.id not in selected]
        self._clear_singleton_effect_groups(program)
        self.selected_clip = None
        self._clips_changed(refresh_details=True)
        self.statusBar().showMessage(f"已删除 {len(selected)} 个片段。", 4500)

    def _clips_changed(self, *, refresh_details: bool, assets=False, layout=False):
        self._mark_dirty("all" if layout else "content")
        if layout:
            self._sync_layout_widgets()
        self._refresh_timeline()
        if refresh_details:
            self._rebuild_details()
        self._refresh_preview(program=self._current_program(), assets=assets, layout=layout)

    @staticmethod
    def _limit_clip_fades(clip: Clip, duration_ms: int) -> bool:
        if max(clip.fade_in_ms, clip.fade_out_ms) <= duration_ms:
            return False
        clip.fade_in_ms = min(clip.fade_in_ms, duration_ms)
        clip.fade_out_ms = min(clip.fade_out_ms, duration_ms)
        return True

    def _selected_timeline_clips(self) -> list[Clip]:
        return [clip for clip in self._current_program().clips if clip.id in self.timeline.selected_ids]

    @staticmethod
    def _effect_params(clip: Clip) -> dict:
        defaults = effect_defaults(clip.source) if clip.source in EFFECTS else {}
        return defaults | clip.params

    @staticmethod
    def _can_group_effect_clips(clips: list[Clip]) -> bool:
        return len(clips) >= 2 and all(clip.kind == "effect" and clip.source == clips[0].source
                                       and (clip.source != PROCEDURAL or clip.params.get("definition")
                                            == clips[0].params.get("definition")) for clip in clips)

    @staticmethod
    def _clear_singleton_effect_groups(program: Program) -> None:
        counts = Counter(clip.effect_group_id for clip in program.clips if clip.effect_group_id)
        for clip in program.clips:
            if counts[clip.effect_group_id] == 1:
                clip.effect_group_id = ""

    def select_matching_effect_clips(self):
        reference = self._current_clip()
        if reference is None or reference.kind != "effect":
            self.statusBar().showMessage("请先选择一个效果片段。", 4500)
            return
        params = self._effect_params(reference)
        matches = [clip.id for clip in self._current_program().clips
                   if clip.kind == "effect" and clip.source == reference.source and self._effect_params(clip) == params]
        self._clip_selected(reference.id, matches)
        if len(matches) == 1:
            self.statusBar().showMessage("当前节目只有这一个片段使用相同的效果和参数。", 4500)
        else:
            self.statusBar().showMessage(f"已选中 {len(matches)} 个相同效果片段。", 4500)

    def select_effect_group(self):
        reference = self._current_clip()
        if reference is None or not reference.effect_group_id:
            self.statusBar().showMessage("请先选择已编组的效果片段。", 4500)
            return
        members = [clip.id for clip in self._current_program().clips if clip.effect_group_id == reference.effect_group_id]
        self._clip_selected(reference.id, members)

    def group_effect_clips(self):
        clips = self._selected_timeline_clips()
        reference = self._current_clip()
        if reference is None or not self._can_group_effect_clips(clips):
            self.statusBar().showMessage("请选择至少两个同类型的效果片段。", 4500)
            return
        if reference.effect_group_id and all(clip.effect_group_id == reference.effect_group_id for clip in clips):
            self.statusBar().showMessage("所选片段已在同一联动组。", 4500)
            return
        params = self._effect_params(reference)
        if any(self._effect_params(clip) != params for clip in clips):
            result = QMessageBox.question(
                self, "编为联动组", f"将这 {len(clips)} 个片段的效果参数统一为「{reference.name}」当前设置？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if result != QMessageBox.StandardButton.Yes:
                return
        group_id = new_id()
        for clip in clips:
            clip.effect_group_id = group_id
            clip.params = deepcopy(reference.params)
        self._clear_singleton_effect_groups(self._current_program())
        self._clips_changed(refresh_details=True)
        self.statusBar().showMessage(f"已联动 {len(clips)} 个片段。选择其中任一片段即可一起修改效果参数。", 5500)

    def ungroup_effect_clips(self):
        clips = [clip for clip in self._selected_timeline_clips() if clip.effect_group_id]
        if not clips:
            self.statusBar().showMessage("请选择已编组的效果片段。", 4500)
            return
        for clip in clips:
            clip.effect_group_id = ""
        self._clear_singleton_effect_groups(self._current_program())
        self._clips_changed(refresh_details=True)
        self.statusBar().showMessage(f"已解除所选 {len(clips)} 个片段的联动。", 4500)

    def _update_clip(self, clip_id: str, *, refresh_details=False, **updates):
        program = self._current_program()
        position = next((i for i, clip in enumerate(program.clips) if clip.id == clip_id), None)
        if position is None:
            return
        original = program.clips[position]
        candidate = replace(original, **updates)
        if candidate == original:
            return
        program_end = program.duration_ms
        duration = candidate.duration_in(program_end)
        error = None
        if candidate.start_ms < 0 or duration < 1 or candidate.end_in(program_end) > program_end:
            error = "片段须放在节目时长范围内。"
        elif (overlapping_clips(program, clip_id, candidate.target_groups, candidate.start_ms, duration,
                                layer=candidate.track)
              - overlapping_clips(program, clip_id, original.target_groups, original.start_ms, original.duration_in(program_end),
                                  layer=original.track)):
            error = "此分组的同一层级已有片段。"
        elif candidate.kind == "video":
            asset = next(asset for asset in self.project.assets if asset.id == candidate.source)
            if candidate.source_in_ms + duration > asset.duration_ms:
                error = "源视频入点和片段时长超出了素材范围。"
            params = candidate.params
            if params.get("crop_left", 0) >= params.get("crop_right", 1) or params.get("crop_top", 0) >= params.get("crop_bottom", 1):
                error = "裁切范围须保留可见画面。"
        elif (candidate.params != original.params or candidate.target_groups != original.target_groups) and (
            (valid_pixel_fill(fill := candidate.params.get("pixel_fill")) and fill.get("basis", "wiring") == "wiring")
            or (candidate.source == PROCEDURAL and validate_parameters(candidate.params).uses_wiring)
        ):
            routes = pixel_group_status(self.project.layout)
            targets = [candidate.target_groups]
            if candidate.effect_group_id and candidate.params != original.params:
                targets.extend(member.target_groups for member in program.clips
                               if member.id != clip_id and member.effect_group_id == candidate.effect_group_id)
            if not all(can_fill_pixels(routes, groups) for groups in targets):
                error = "此效果要求目标灯珠有完整且不重复的接线地址。"
        if error:
            self.statusBar().showMessage(error, 4500)
            QTimer.singleShot(0, self._rebuild_details)
            return
        fades_clamped = self._limit_clip_fades(candidate, duration)
        program.clips[position] = candidate
        if candidate.effect_group_id and candidate.params != original.params:
            for member in program.clips:
                if member is not candidate and member.effect_group_id == candidate.effect_group_id:
                    member.params = deepcopy(candidate.params)
        program.track_count = max(program.track_count, candidate.track + 1)
        self._clips_changed(refresh_details=refresh_details or fades_clamped or duration != original.duration_in(program_end))
        if candidate.target_groups != original.target_groups:
            rows = self.timeline.lane_rows(candidate)
            if rows and self.timeline.active_lane not in rows:
                self.timeline.set_lane(rows[0])
                self._ensure_lane_visible(rows[0])

    def _rebuild_details(self):
        content = QWidget()
        content.setObjectName("scrollBody")
        panel = QVBoxLayout(content)
        panel.setContentsMargins(10, 2, 10, 10)
        panel.setSpacing(9)
        clip = self._current_clip()
        selected_count = len(self.timeline.selected_ids)
        if selected_count > 1:
            card = self._inspector_card(panel, f"已选中 {selected_count} 个片段")
            card.addWidget(hint("拖动任一选中片段可整批移动。Ctrl+C 复制，Delete 删除。"))
            clips = self._selected_timeline_clips()
            same_group = bool(clip and clip.effect_group_id and all(item.effect_group_id == clip.effect_group_id for item in clips))
            action_row = QHBoxLayout()
            if same_group:
                card.addWidget(hint("下方的效果参数会同步到联动组的所有片段。"))
            elif clip is not None and self._can_group_effect_clips(clips):
                group = make_button("编为联动组", self.group_effect_clips, primary=True)
                group.setToolTip(f"将所选片段的效果参数与「{clip.name}」同步")
                action_row.addWidget(group)
            if any(item.effect_group_id for item in clips):
                action_row.addWidget(make_button("解除联动", self.ungroup_effect_clips))
            if action_row.count():
                card.addLayout(action_row)
            delete = make_button("删除所选片段", self.delete_clip)
            delete.setProperty("role", "danger")
            card.addWidget(delete)
            if same_group:
                content.setProperty("clipId", clip.id)
                self._parameter_fields(panel, clip)
        elif clip is None:
            card = self._inspector_card(panel)
            card.addWidget(hint("点击片段可编辑。按住 Ctrl 点选，或从时间轴空白处拖动框选多个片段。"))
        else:
            content.setProperty("clipId", clip.id)
            summary = self._inspector_card(panel)
            self._clip_summary(summary, clip)
            if clip.kind == "video" and clip.source in self._missing_video_ids:
                warning = hint("视频文件缺失，可在素材库选中对应视频后重新定位。")
                warning.setObjectName("layoutWarning")
                summary.addWidget(warning)
            self._clip_fields(panel, clip)
            self._parameter_fields(panel, clip)
            self._target_fields(panel, clip)
            if clip.kind == "effect":
                self._effect_link_controls(panel, clip)
            footer = QHBoxLayout()
            footer.setSpacing(7)
            if clip.kind == "effect":
                footer.addWidget(make_button("保存为自定义预设…", self.save_preset), 1)
            else:
                footer.addStretch()
            delete = make_button("删除片段", self.delete_clip)
            delete.setProperty("role", "danger")
            footer.addWidget(delete)
            panel.addLayout(footer)
        panel.addStretch()
        scrollbar = self.details_scroll.verticalScrollBar()
        position = scrollbar.value()
        previous = self.details_scroll.takeWidget()
        restore_scroll = clip is not None and previous is not None and previous.property("clipId") == clip.id
        if previous is not None:
            previous.deleteLater()
        self.details_scroll.setWidget(content)
        scrollbar.setValue(position if restore_scroll else 0)

    def _effect_link_controls(self, panel: QVBoxLayout, clip: Clip) -> None:
        matches = make_button("选中相同效果片段", self.select_matching_effect_clips)
        matches.setToolTip("选中当前节目中效果类型和参数都相同的片段")
        panel.addWidget(matches)
        if clip.effect_group_id:
            count = sum(member.effect_group_id == clip.effect_group_id for member in self._current_program().clips)
            panel.addWidget(hint(f"效果联动 · {count} 个片段会同步参数"))
            actions = QHBoxLayout()
            actions.addWidget(make_button("选中同组", self.select_effect_group))
            actions.addWidget(make_button("解除此片段联动", self.ungroup_effect_clips))
            panel.addLayout(actions)

    @staticmethod
    def _inspector_card(panel: QVBoxLayout, title: str = "") -> QVBoxLayout:
        frame = QFrame()
        frame.setObjectName("subcard")
        content = QVBoxLayout(frame)
        content.setContentsMargins(9, 8, 9, 9)
        content.setSpacing(7)
        if title:
            content.addWidget(heading(title))
        panel.addWidget(frame)
        return content

    @staticmethod
    def _clip_summary(content: QVBoxLayout, clip: Clip) -> None:
        row = QHBoxLayout()
        row.setSpacing(6)
        title = ElidedLabel(clip.name)
        title.setObjectName("inspectTitle")
        title.setToolTip(clip.name)
        row.addWidget(title, 1)
        kind = QLabel("视频片段" if clip.kind == "video" else "效果片段")
        kind.setObjectName("kindPill")
        row.addWidget(kind)
        content.addLayout(row)

        groups = list(map(group_label, clip.target_groups)) or ["全部灯位"]
        grid = QGridLayout()
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(4)
        for index, text in enumerate(groups[:3] + ([f"＋{len(groups) - 3} 组"] if len(groups) > 3 else [])):
            chip = ElidedLabel(text)
            chip.setObjectName("groupPill")
            chip.setFixedHeight(22)
            chip.setMargin(5)
            chip.setToolTip("、".join(groups) if index == 3 else text)
            grid.addWidget(chip, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        content.addLayout(grid)

    @staticmethod
    def _labeled_field(label: str, field: QWidget) -> QWidget:
        block = QWidget()
        column = QVBoxLayout(block)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)
        title = hint(label)
        title.setBuddy(field)
        column.addWidget(title)
        column.addWidget(field)
        return block

    @staticmethod
    def _form(panel: QVBoxLayout) -> QFormLayout:
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setVerticalSpacing(6)
        panel.addLayout(form)
        return form

    def _clip_fields(self, panel: QVBoxLayout, clip: Clip):
        program = self._current_program()
        duration = clip.duration_in(program.duration_ms)
        time_card = self._inspector_card(panel, "播放范围")
        rec = QGridLayout()
        rec.setSpacing(6)
        rec.setColumnStretch(0, 1)
        rec.setColumnStretch(1, 1)
        time_card.addLayout(rec)
        rows = [
            ("开始", "start_ms", 0, program.duration_ms),
            ("时长", "duration_ms", 1, program.duration_ms),
            ("淡入", "fade_in_ms", 0, duration),
            ("淡出", "fade_out_ms", 0, duration),
        ]
        if clip.kind == "video":
            asset = next(asset for asset in self.project.assets if asset.id == clip.source)
            rows.append(("源视频入点", "source_in_ms", 0, asset.duration_ms))
        for index, (label, key, minimum, maximum) in enumerate(rows):
            field = self._seconds_field(minimum, maximum)
            field.setValue((duration if key == "duration_ms" else getattr(clip, key)) / 1000)
            if key == "duration_ms" and clip.until_end:
                field.setEnabled(False)
            field.valueChanged.connect(lambda value, attr=key: self._update_clip(clip.id, **{attr: round(value * 1000)}))
            rec.addWidget(self._labeled_field(label, field), index // 2, index % 2, 1, 2 if index == 4 else 1)
        if clip.kind == "effect":
            follow_end = QCheckBox("直到节目结束")
            follow_end.setChecked(clip.until_end)
            follow_end.setToolTip("节目时长变化时，片段终点会随之调整。向左拖动片段右边缘可恢复固定时长。")
            follow_end.toggled.connect(lambda enabled: self._update_clip(
                clip.id, refresh_details=True, until_end=enabled, duration_ms=duration,
            ))
            time_card.addWidget(follow_end)

    def _target_fields(self, panel: QVBoxLayout, clip: Clip):
        composite = self._inspector_card(panel, "合成与灯位分组")
        opacity = self._numeric_field(0, 100, clip.opacity * 100, decimals=0, suffix=" %", step=1)
        composite.addWidget(self._slider_field("不透明度", opacity, lambda value: self._update_clip(clip.id, opacity=value / 100)))
        form = self._form(composite)
        blend = QComboBox()
        blend.addItem("普通覆盖", "normal")
        blend.addItem("加色叠加", "add")
        blend.setCurrentIndex(max(0, blend.findData(clip.blend)))
        blend.currentIndexChanged.connect(lambda _value: self._update_clip(clip.id, blend=blend.currentData()))
        form.addRow("混合", blend)
        labels = [group_label(group) for group in clip.target_groups]
        group_text = labels[0] if len(labels) == 1 else f"共享 · {len(labels)} 组" if labels else "全部灯位"
        groups = make_button(group_text, lambda: self._choose_groups(clip.id))
        groups.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        groups.setToolTip("、".join(labels) if labels else "作用于所有灯位")
        form.addRow("灯位分组", groups)
        available = {point.group for point in self.project.layout.points}
        missing = sorted(set(clip.target_groups) - available)
        if missing:
            warning = QLabel(f"缺少分组 {'、'.join(map(group_label, missing))}")
            warning.setObjectName("layoutWarning")
            warning.setWordWrap(True)
            form.addRow(warning)

    @staticmethod
    def _numeric_field(minimum, maximum, value, *, decimals=2, suffix="", step=0.1):
        field = QDoubleSpinBox()
        field.setDecimals(decimals)
        field.setRange(minimum, maximum)
        field.setValue(value)
        field.setSingleStep(step)
        field.setSuffix(suffix)
        field.setKeyboardTracking(False)
        return field

    def _slider_field(self, label: str, field: QDoubleSpinBox, change: Callable[[float], None]) -> QWidget:
        control = QWidget()
        column = QVBoxLayout(control)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        row = QHBoxLayout()
        caption = hint(label)
        caption.setBuddy(field)
        row.addWidget(caption, 1)
        field.setFixedWidth(91)
        row.addWidget(field)
        column.addLayout(row)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setAccessibleName(label)
        slider.setToolTip(label)
        precision = 10 ** field.decimals()
        slider.setRange(round(field.minimum() * precision), round(field.maximum() * precision))
        slider.setSingleStep(max(1, round(field.singleStep() * precision)))
        slider.setValue(round(field.value() * precision))
        column.addWidget(slider)
        slider.valueChanged.connect(lambda value: field.setValue(value / precision))
        slider.sliderPressed.connect(self.history.begin_gesture)
        slider.sliderReleased.connect(self.history.end_gesture)

        def sync(value: float) -> None:
            with QSignalBlocker(slider):
                slider.setValue(round(value * precision))
            change(value)

        field.valueChanged.connect(sync)
        return control

    def _parameter_fields(self, panel: QVBoxLayout, clip: Clip):
        is_video = clip.kind == "video"
        card = self._inspector_card(panel, "视频画面" if is_video else "灯效参数")
        if not is_video and clip.source == PROCEDURAL:
            self._procedural_fields(card, clip)
            return
        if not is_video and clip.source not in EFFECTS:
            card.addWidget(hint(f"当前版本无法编辑效果「{clip.source}」的参数。"))
            return
        defaults = video_defaults() if is_video else effect_defaults(clip.source)
        params = defaults | clip.params
        if is_video:
            fit = QComboBox()
            for label, value in (("适应", "contain"), ("填充", "cover"), ("拉伸", "stretch")):
                fit.addItem(label, value)
            fit.setCurrentIndex(max(0, fit.findData(params["fit"])))
            fit.currentIndexChanged.connect(lambda _index: self._update_parameter(clip.id, "fit", fit.currentData()))
            self._form(card).addRow("缩放方式", fit)
        else:
            swatches = QHBoxLayout()
            swatches.setSpacing(6)
            for key, label in (("color", "主色"), ("color2", "辅色")):
                if key in defaults:
                    color = QColor(str(params[key]))
                    button = make_button(color.name().upper() if color.isValid() else label,
                                         lambda _checked=False, attr=key: self._choose_color(clip.id, attr))
                    swatch = QPixmap(20, 12)
                    swatch.fill(color if color.isValid() else QColor("#111820"))
                    button.setIcon(QIcon(swatch))
                    button.setIconSize(swatch.size())
                    button.setToolTip(f"{label} · {params[key]}")
                    button.setAccessibleName(label)
                    swatches.addWidget(self._labeled_field(label, button), 1)
            if swatches.count():
                card.addLayout(swatches)
        style = {
            "speed": ("速度", 0, 30, 1, " 周/秒"),
            "direction": ("方向", -360, 360, 1, "°"),
            "width": ("宽度", 0, 100, 100, " %"),
            "density": ("密度", 0, 100, 100, " %"),
            "scale": ("缩放", 10, 800, 100, " %"),
            "rotation": ("旋转", -360, 360, 1, "°"),
            "brightness": ("亮度", 0, 300, 100, " %"),
            "contrast": ("对比度", 0, 300, 100, " %"),
            "crop_left": ("裁切左边界", 0, 100, 100, " %"),
            "crop_top": ("裁切上边界", 0, 100, 100, " %"),
            "crop_right": ("裁切右边界", 0, 100, 100, " %"),
            "crop_bottom": ("裁切下边界", 0, 100, 100, " %"),
        }
        crop = QGridLayout()
        crop.setSpacing(6)
        crop_index = 0
        for key in defaults:
            if key not in style:
                continue
            label, minimum, maximum, scale, suffix = style[key]
            field = self._numeric_field(minimum, maximum, float(params[key]) * scale, suffix=suffix, step=0.1 if key == "speed" else 1)
            change = lambda value, attr=key, weight=scale: self._update_parameter(clip.id, attr, value / weight)
            if key.startswith("crop_"):
                field.valueChanged.connect(change)
                crop.addWidget(self._labeled_field(label, field), crop_index // 2, crop_index % 2)
                crop_index += 1
            else:
                card.addWidget(self._slider_field(label, field, change))
        if crop_index:
            card.addLayout(crop)
        if not is_video:
            self._pixel_fill_fields(card, clip)

    def _pixel_fill_fields(self, card: QVBoxLayout, clip: Clip):
        fill = clip.params.get("pixel_fill")
        enabled = valid_pixel_fill(fill)
        toggle = QCheckBox("逐步填充")
        toggle.setToolTip("已填充的灯珠持续显示原效果。未填充的位置可显示其他层。")
        toggle.setChecked(enabled)
        default_duration = min(1000, clip.duration_in(self._current_program().duration_ms))
        def toggle_fill(checked):
            value = None
            if checked:
                value = {"duration_ms": default_duration, "order": "forward"}
                if not can_fill_pixels(pixel_group_status(self.project.layout), clip.target_groups):
                    value["basis"] = "rows"
            self._update_parameter(clip.id, "pixel_fill", value, refresh_details=True)

        toggle.toggled.connect(toggle_fill)
        card.addWidget(toggle)
        if enabled:
            form = self._form(card)
            basis = QComboBox()
            for value, label in PIXEL_FILL_BASES.items():
                basis.addItem(label, value)
            current_basis = fill.get("basis", "wiring")
            basis.setCurrentIndex(basis.findData(current_basis))
            order = QComboBox()
            for value in PIXEL_FILL_ORDERS:
                order.addItem(fill_order_label(current_basis, value), value)
            order.setCurrentIndex(order.findData(fill["order"]))
            duration = self._seconds_field(1)
            duration.setValue(fill["duration_ms"] / 1000)
            steps = QSpinBox()
            steps.setRange(0, 1024)
            steps.setSpecialValueText("按实际位置")
            steps.setValue(fill.get("steps", 0))
            angle = None
            form.addRow("分批依据", basis)
            if current_basis == "axis":
                angle = self._numeric_field(-360, 360, fill.get("angle", 0), suffix="°", step=1)
                form.addRow("推进角度", angle)

            def update_fill(refresh_details=False):
                value = {"duration_ms": round(duration.value() * 1000), "order": order.currentData()}
                if basis.currentData() != "wiring":
                    value["basis"] = basis.currentData()
                if steps.value():
                    value["steps"] = steps.value()
                if basis.currentData() == "axis" and angle is not None:
                    value["angle"] = angle.value()
                if "keyframes" in fill:
                    value["keyframes"] = fill["keyframes"]
                self._update_parameter(clip.id, "pixel_fill", value, refresh_details=refresh_details)

            form.addRow("填充方向", order)
            form.addRow("填满用时", duration)
            form.addRow("分几格", steps)
            if "keyframes" in fill:
                form.addRow("填充节奏", hint(f"已设置 {len(fill['keyframes'])} 个进度点"))
            basis.currentIndexChanged.connect(lambda: update_fill(refresh_details=True))
            order.currentIndexChanged.connect(lambda: update_fill())
            duration.valueChanged.connect(lambda: update_fill())
            steps.valueChanged.connect(lambda: update_fill())
            if angle is not None:
                angle.valueChanged.connect(lambda: update_fill())

    def _update_parameter(self, clip_id: str, key: str, value, refresh_details=False):
        clip = self._current_clip()
        if clip is not None and clip.id == clip_id:
            self._update_clip(clip_id, params=clip.params | {key: value}, refresh_details=refresh_details)

    def _procedural_fields(self, card, clip: Clip):
        controls = clip.params["definition"].get("parameters", {})
        values = parameter_values(controls, clip.params.get("values", {}))
        form = self._form(card)
        for name, spec in controls.items():
            if spec["type"] == "color":
                field = make_button(values[name], lambda _checked=False, attr=name: self._custom_color(clip.id, attr))
                swatch = QPixmap(18, 12)
                swatch.fill(QColor(values[name]))
                field.setIcon(QIcon(swatch))
            else:
                field = QDoubleSpinBox()
                field.setDecimals(5)
                field.setKeyboardTracking(False)
                field.setRange(spec["min"], spec["max"])
                field.setSingleStep(max(0.00001, min(1, (spec["max"] - spec["min"]) / 100)))
                field.setValue(values[name])
                field.valueChanged.connect(lambda value, attr=name: self._set_custom_value(clip.id, attr, value))
            form.addRow(spec["label"], field)
        card.addWidget(make_button("编辑本片段的灯效程序…", lambda: self._edit_custom_clip(clip.id)))

    def _set_custom_value(self, clip_id, name, value, *, refresh=False):
        clip = self._current_clip()
        if clip is not None and clip.id == clip_id and clip.source == PROCEDURAL:
            values = clip.params.get("values", {}) | {name: value}
            self._update_parameter(clip_id, "values", values, refresh_details=refresh)

    def _custom_color(self, clip_id, name):
        clip = self._current_clip()
        if clip is not None and clip.id == clip_id and clip.source == PROCEDURAL:
            controls = clip.params["definition"].get("parameters", {})
            value = parameter_values(controls, clip.params.get("values", {}))[name]
            color = QColorDialog.getColor(QColor(value), self, "选择灯光颜色")
            if color.isValid():
                self._set_custom_value(clip_id, name, color.name().upper(), refresh=True)

    def _edit_custom_clip(self, clip_id):
        clip = self._current_clip()
        if clip is not None and clip.id == clip_id and clip.source == PROCEDURAL:
            if (params := self._effect_program_dialog(clip.name, clip.params)) is not None:
                self._update_clip(clip.id, params=params, refresh_details=True)

    def _effect_program_dialog(self, name, params):
        definition = params["definition"]
        dialog = FramelessDialog(self)
        dialog.setWindowTitle(f"编辑灯效 · {name}")
        dialog.resize(720, 560)
        content = QWidget()
        dialog.set_client_widget(content)
        layout = QVBoxLayout(content)
        tabs = QTabWidget()
        code = QPlainTextEdit(definition["code"])
        code.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        code.setAccessibleName("灯效程序")
        metadata = QPlainTextEdit(json.dumps(definition.get("parameters", {}), ensure_ascii=False, indent=2))
        metadata.setAccessibleName("可调参数定义")
        tabs.addTab(code, "灯效程序")
        tabs.addTab(metadata, "参数定义")
        layout.addWidget(tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)
        result = None

        def accept():
            nonlocal result
            try:
                controls = json.loads(metadata.toPlainText())
                edited = {"version": 1, "code": code.toPlainText(), "parameters": controls}
                compiled = compile_effect(edited)
                before = definition.get("parameters", {})
                preserve = {key: value for key, value in params.get("values", {}).items()
                            if key in controls and controls[key] == before.get(key)}
                values = parameter_values(compiled.parameters, preserve)
            except json.JSONDecodeError as error:
                QMessageBox.warning(dialog, "参数定义无效", f"参数定义的 JSON 在第 {error.lineno} 行无法读取。")
                return
            except ValueError as error:
                QMessageBox.warning(dialog, "无法保存灯效", str(error))
                return
            result = params | {"definition": edited, "values": values}
            dialog.accept()

        buttons.accepted.connect(accept)
        return result if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _choose_color(self, clip_id: str, key: str):
        clip = self._current_clip()
        if clip is not None and clip.id == clip_id:
            initial = clip.params.get(key, effect_defaults(clip.source)[key])
            color = QColorDialog.getColor(QColor(initial), self, "选择灯光颜色")
            if color.isValid():
                self._update_parameter(clip_id, key, color.name(), refresh_details=True)

    def _choose_groups(self, clip_id: str):
        clip = self._current_clip()
        if clip is None or clip.id != clip_id:
            return
        existing = list(dict.fromkeys(point.group for point in self.project.layout.points))
        if not existing and not clip.target_groups:
            QMessageBox.information(self, "选择灯位分组", "请先在布灯图中添加灯位分组。")
            return
        dialog = FramelessDialog(self)
        dialog.setWindowTitle("选择灯位分组")
        dialog.resize(410, 390)
        content = QWidget()
        view = QVBoxLayout(content)
        view.addWidget(hint("勾选要共用一个画面的分组。全部取消时，片段作用于所有灯位。"))
        selection = QListWidget()
        available = set(existing)
        for group in dict.fromkeys([*existing, *clip.target_groups]):
            label = group_label(group)
            item = QListWidgetItem(label if group in available else f"{label}（缺失）")
            item.setData(USER_DATA, group)
            item.setCheckState(Qt.CheckState.Checked if group in clip.target_groups else Qt.CheckState.Unchecked)
            selection.addItem(item)
        view.addWidget(selection, 1)

        def select_existing():
            for index in range(selection.count()):
                item = selection.item(index)
                item.setCheckState(Qt.CheckState.Checked if item.data(USER_DATA) in available else Qt.CheckState.Unchecked)

        select_all = make_button("全选现有分组", select_existing)
        select_all.setEnabled(bool(available))
        view.addWidget(select_all, alignment=Qt.AlignmentFlag.AlignLeft)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        view.addWidget(buttons)
        dialog.set_client_widget(content)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected = [selection.item(i).data(USER_DATA) for i in range(selection.count())
                        if selection.item(i).checkState() == Qt.CheckState.Checked]
            self._update_clip(clip_id, target_groups=selected, refresh_details=True)

    def save_preset(self):
        clip = self._current_clip()
        if clip is None or clip.kind != "effect" or len(self.timeline.selected_ids) > 1:
            self.statusBar().showMessage("请先选中一个效果片段。", 4000)
            return
        name = self._prompt_text("保存效果预设", "预设名称", clip.name)
        if not name:
            return
        preset = Preset(name=name, effect=clip.source, params=deepcopy(clip.params))
        self.project.presets.append(preset)
        self._mark_dirty()
        self.library_tabs.setCurrentIndex(0)
        self._refresh_library(preset_id=preset.id)
        self.effect_list.scrollToItem(self.effect_list.currentItem())
        self.statusBar().showMessage(f"已保存预设「{name}」。", 4000)

    def _preset_menu(self, position):
        item = self.effect_list.itemAt(position)
        if item is None or item.data(USER_DATA)[0] != "preset":
            return
        self.effect_list.setCurrentItem(item)
        menu = QMenu(self.effect_list)
        preset = next(preset for preset in self.project.presets if preset.id == item.data(USER_DATA)[1])
        edit = menu.addAction("编辑工程灯效…") if preset.effect == PROCEDURAL else None
        remove = menu.addAction("删除预设…")
        selected = menu.exec(self.effect_list.viewport().mapToGlobal(position))
        if selected == remove:
            self.delete_preset()
        elif edit is not None and selected == edit:
            params = self._effect_program_dialog(preset.name, preset.params)
            if params is not None and params != preset.params:
                preset.params = params
                self._mark_dirty()
                self._refresh_library(preset_id=preset.id)
        menu.deleteLater()

    def delete_preset(self):
        item = self.effect_list.currentItem()
        if item is None:
            return
        kind, preset_id = item.data(USER_DATA)
        if kind != "preset":
            return
        preset = next(preset for preset in self.project.presets if preset.id == preset_id)
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        answer = QMessageBox.question(self, "删除预设", f"从素材库删除预设「{preset.name}」？",
                                      buttons, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.project.presets.remove(preset)
        self._mark_dirty()
        self._refresh_library()
        self.statusBar().showMessage(f"已删除预设「{preset.name}」。", 4000)

    def _layout_changed(self, kind="layout", affected=None):
        self._mark_dirty(kind, affected)
        self._refresh_layout_change(kind)

    def _refresh_layout_change(self, kind):
        if kind == "all":
            self._sync_layout_widgets()
        elif kind in ("layout", "wiring"):
            self.player_settings.refresh_usage()
        if kind in ("all", "layout", "groups"):
            self._update_project_status()
            self._refresh_timeline()
            self._rebuild_details()
        if kind in ("all", "layout", "groups", "geometry"):
            visible = self.pages.currentIndex() == EFFECTS_PAGE
            if kind != "all":
                if visible:
                    self.preview_canvas.refresh_geometry()
                self._stage_geometry_pending = not visible
            if kind in ("all", "layout"):
                self.preview_canvas.set_colors(None)
            program = self._current_program() if kind == "all" else None
            self._refresh_preview(program=program, layout=True, request=visible)
        elif kind in ("wiring", "devices"):
            self._refresh_preview(layout=True, request=self.pages.currentIndex() == EFFECTS_PAGE)

    def _player_settings_changed(self, kind="settings"):
        self.layout_editor.refresh_port_status()
        if kind in ("wiring", "devices"):
            self.layout_editor.canvas.refresh_geometry()
        self._mark_dirty(kind)
        if kind in ("wiring", "devices"):
            self._refresh_preview(layout=True, request=self.pages.currentIndex() == EFFECTS_PAGE)
        self._update_player_badge()

    def _rename_layout(self):
        layout = self.project.layout
        name = self.layout_name.text().strip() or layout.name
        self.layout_name.setText(name)
        if layout.name != name:
            layout.name = name
            self._mark_dirty("layout_name")
            self._refresh_layout_summary()

    def ai_document_state(self) -> tuple:
        return id(self.project), self._current_program().id, self.history.checkpoint

    def ai_edit_context(self) -> EditContext:
        workspace = ("layout", "effects", "players")[self.pages.currentIndex()]
        in_effects = workspace == "effects"
        selected = self.ai_player_row() if workspace == "players" else -1
        return EditContext.capture(self._current_program(), self.project.layout,
                                   (clip.id for clip in self.ai_selected_clips()) if in_effects else (),
                                   self.timeline.position_ms if in_effects else 0,
                                   assets=(asset for asset in self.project.assets if _video_file_available(asset)),
                                   presets=self.project.presets,
                                   programs=self.project.programs, workspace=workspace,
                                   commands=self._ai_commands(),
                                   selected_player=f"d{selected + 1}" if selected >= 0 else None,
                                   layout_selection=self.layout_editor.canvas.selection if workspace == "layout" else ())

    @property
    def ai_in_layout(self) -> bool:
        return self.pages.currentIndex() == LAYOUT_PAGE

    @property
    def ai_in_players(self) -> bool:
        return self.pages.currentIndex() == PLAYERS_PAGE

    def ai_player_row(self) -> int:
        return (self.player_settings.devices.currentRow() if self._ai_player_preview_row is None
                else self._ai_player_preview_row)

    def ai_selected_clips(self) -> list[Clip]:
        chosen = self._ai_preview_return.selected_ids if self.ai_previewing else self.timeline.selected_ids
        return [clip for clip in self._current_program().clips if clip.id in chosen]

    def ai_missing_video(self, program: Program) -> str | None:
        current = self._current_program()
        existing = {clip.id: clip for clip in current.clips} if program.id == current.id else {}
        added = {clip.source: clip.name for clip in program.clips
                 if clip.kind == "video" and clip != existing.get(clip.id)}
        for asset in self.project.assets:
            if _video_file_available(asset):
                added.pop(asset.id, None)
        return next(iter(added.values()), None)

    @property
    def ai_previewing(self) -> bool:
        return self._ai_preview is not None

    @property
    def ai_draft_previewing(self) -> bool:
        return self.ai_previewing or self._ai_layout_preview or self._ai_player_preview_row is not None

    def preview_ai_draft(self, draft: Reply) -> None:
        if self.ai_in_layout and draft.layout is not None:
            self.layout_editor.show_layout_draft(draft.layout)
            self._ai_layout_preview = True
            return
        if self.ai_in_players and draft.layout is not None:
            self._ai_player_preview_row = self.ai_player_row()
            self.player_settings.set_layout(draft.layout)
            if self._ai_player_preview_row >= 0:
                self.player_settings.devices.setCurrentRow(min(self._ai_player_preview_row, len(draft.layout.players) - 1))
            self.player_settings.setEnabled(False)
            return
        program = draft.program or draft.effect_preview
        if program is None:
            return
        if self.pages.currentIndex() != EFFECTS_PAGE:
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            self.details_tabs.setCurrentWidget(self.ai_panel)
        self.preview_ai_program(program, draft.layout)

    def _playback_program(self) -> Program:
        return self._ai_preview if self._ai_preview is not None else self._current_program()

    def preview_ai_program(self, program: Program, layout: Layout | None = None) -> None:
        previous_draft = self._ai_preview
        same_layout = layout is self._ai_preview_layout
        if not self.ai_previewing:
            self._ai_preview_return = _PreviewReturn(
                self.frame, self.timeline.selected_ids, self.timeline.active_lane,
                (self.timeline_scroll.horizontalScrollBar().value(), self.timeline_scroll.verticalScrollBar().value()),
                self.preview_canvas.center, self.preview_canvas.scale,
            )
        self._pause()
        self._ai_preview = program
        self._ai_preview_layout = layout
        if not same_layout:
            self.preview_canvas.set_layout(layout if layout is not None else self.project.layout)
            if layout is None:
                self.preview_canvas.center = self._ai_preview_return.center
                self.preview_canvas.scale = self._ai_preview_return.scale
        self._set_draft_controls(True)
        self._sync_program_settings(program)
        self._refresh_timeline()
        self._refresh_preview(program=program, layout=not same_layout, request=False)
        current_id = self._current_program().id
        if previous_draft is not None and (previous_draft.id == current_id) == (program.id == current_id):
            frame = frame_at_time(frame_time_ms(self.frame, previous_draft.fps), program.fps)
        else:
            frame = self._ai_preview_return.frame if program.id == current_id else 0
        self._set_frame(frame, follow=True)

    def _set_draft_controls(self, previewing: bool):
        self.timeline.set_preview_only(previewing)
        self.effect_sidebar.setEnabled(not previewing)
        self.fps_field.setEnabled(not previewing)
        self.duration_field.setEnabled(not previewing)
        self.details_tabs.setTabEnabled(0, not previewing)
        self.program_menu.setEnabled(not previewing)
        self.group_warning.setEnabled(not previewing)
        self.selected_group_button.setEnabled(not previewing)

    def end_ai_preview(self) -> None:
        if self._ai_player_preview_row is not None:
            row, self._ai_player_preview_row = self._ai_player_preview_row, None
            self.player_settings.set_layout(self.project.layout)
            self.player_settings.devices.setCurrentRow(row)
            self.player_settings.setEnabled(True)
            self.ai_panel.preview_ended()
        if self._ai_layout_preview:
            self._ai_layout_preview = False
            self.layout_editor.end_layout_draft()
            self.ai_panel.preview_ended()
        if not self.ai_previewing:
            return
        original, self._ai_preview_return = self._ai_preview_return, None
        self._ai_preview = None
        had_layout = self._ai_preview_layout is not None
        self._ai_preview_layout = None
        if had_layout:
            self.preview_canvas.layout = self.project.layout
            self.preview_canvas.center, self.preview_canvas.scale = original.center, original.scale
            self.preview_canvas.set_colors(None)
            self.preview_canvas.refresh_geometry()
        self._pause()
        self._set_draft_controls(False)
        self._sync_program_settings(self._current_program())
        self._refresh_timeline()
        self.timeline.set_selection(self.selected_clip, clip_ids=original.selected_ids)
        self.timeline.set_lane(original.lane)
        self._refresh_preview(program=self._current_program(), layout=had_layout, request=False)
        self._set_frame(original.frame)
        horizontal, vertical = original.scroll
        self.timeline_scroll.horizontalScrollBar().setValue(horizontal)
        self.timeline_scroll.verticalScrollBar().setValue(vertical)
        self.ai_panel.preview_ended()

    def apply_ai_program(self, draft: Reply) -> None:
        program = draft.program
        if draft.presets is not None:
            old = {preset.id: preset for preset in self.project.presets}
            self.project.presets[:] = draft.presets
            last = next((preset.id for preset in reversed(draft.presets) if preset != old.get(preset.id)), None)
            self.library_tabs.setCurrentIndex(0)
            self._refresh_library(preset_id=last)
        if program is None:
            self._mark_dirty()
            return
        reorganized = draft.layout is not None
        if reorganized:
            self.project.layout.points[:] = draft.layout.points
            self.project.layout.fixtures[:] = draft.layout.fixtures
            self.project.layout.players[:] = draft.layout.players
            self.project.layout.name, self.project.layout.grid_mm = draft.layout.name, draft.layout.grid_mm
            changed = {other.id: other for other in draft.related_programs}
            for other in self.project.programs:
                if other.id in changed:
                    other.clips[:] = changed[other.id].clips
        if draft.starter_programs:
            self.project.programs[:] = draft.starter_programs
            if self.project.name == "未命名工程":
                self.project.name = draft.starter_name
            self._mark_dirty("all")
            self._sync_layout_widgets()
            self._refresh_preview(layout=True, request=False)
            self._refresh_programs(program.id)
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            self._fit_timeline()
        elif draft.new_program:
            self.project.programs.append(program)
            self._mark_dirty("all" if reorganized else "content")
            if reorganized:
                self._sync_layout_widgets()
                self._refresh_preview(layout=True, request=False)
            self._refresh_programs(program.id)
        else:
            current = self._current_program()
            ms = frame_time_ms(self.frame, current.fps)
            surviving = {clip.id for clip in program.clips}
            selected = [clip.id for clip in current.clips if clip.id in self.timeline.selected_ids and clip.id in surviving]
            self.selected_clip = self.selected_clip if self.selected_clip in surviving else next(iter(selected), None)
            self.timeline.set_selection(self.selected_clip, clip_ids=selected)
            current.duration_ms, current.fps = program.duration_ms, program.fps
            current.name = program.name
            current.clips[:] = program.clips
            current.track_count = program.track_count
            self._sync_program_settings(current)
            self.program_list.currentItem().setText(current.name)
            self._program_metadata(self.program_list.currentItem(), current)
            self.frame = min(frame_at_time(ms, current.fps), current.frame_count - 1)
            self._clips_changed(refresh_details=True, layout=reorganized)
            self._set_frame(self.frame)

    def _refresh_preview(self, *, program=None, layout=False, assets=False, request=True):
        self.preview_revision += 1
        if program is not None:
            self.preview_program = deepcopy(program)
        if layout:
            self.preview_layout = self._ai_preview_layout if self._ai_preview_layout is not None else self.history.preview_layout()
        if assets:
            self.preview_assets = deepcopy(self.project.assets)
        if request:
            self._request_preview()

    def _request_preview(self):
        key = self.preview_revision, self.frame
        if key == self.requested or self.preview_program is None:
            return
        self.requested = key
        if not self.preview_layout.points or not self.preview_program.clips:
            self.preview_canvas.set_colors(None)
            frame = None
        else:
            frame = self.frame
        self.preview_worker.submit(
            self.preview_revision, self.preview_layout, self.preview_assets, self.preview_program, frame,
        )

    def _show_preview(self, revision: int, frame: int, colors):
        if revision == self.preview_revision and (self.timer.isActive() or frame == self.frame):
            self.preview_canvas.set_colors(colors)

    def _preview_failed(self, revision: int, error: str):
        if revision == self.preview_revision and (revision, error) != self.preview_error:
            self.preview_error = revision, error
            self.statusBar().showMessage(f"预览失败 · {error}", 6000)

    def _preview_missing_media(self, revision: int, names: str):
        if revision == self.preview_revision:
            self.statusBar().showMessage(f"已跳过缺失视频「{names}」。请在视频素材库重新定位。", 7500)

    def _set_frame(self, frame: int, *, follow=False):
        program = self._playback_program()
        self.frame = min(max(0, frame), program.frame_count - 1)
        ms = frame_time_ms(self.frame, program.fps)
        self.timeline.set_position(ms)
        self.timecode.setText(f"{time_label(ms)} / {time_label(program.duration_ms)}")
        prefix = "AI 草稿 · " if self.ai_previewing else ""
        self.stage_hud.setText(f"{prefix}FRAME {self.frame:04d} · {program.fps:02d} FPS")
        if follow:
            self._ensure_time_visible(ms)
        self._request_preview()

    def _ensure_time_visible(self, ms: int):
        scroll = self.timeline_scroll.horizontalScrollBar()
        x = round(self.timeline.x_for_time(ms))
        offset = scroll.value()
        if x > offset + self.timeline_scroll.viewport().width() - 35 or x < offset + Timeline.GUTTER:
            scroll.setValue(max(0, x - Timeline.GUTTER - 20))

    def _seek(self, ms: int):
        self._seek_frame(frame_at_time(ms, self._playback_program().fps))

    def _seek_clip_start(self, clip: Clip):
        program = self._playback_program()
        frame = first_frame_at_or_after(clip.start_ms, program.fps)
        self._seek_frame(frame)
        self._ensure_time_visible(self.timeline.position_ms)
        if frame * 1000 >= clip.end_in(program.duration_ms) * program.fps:
            self.statusBar().showMessage("此片段在当前帧率下没有采样帧。", 4500)

    def _seek_frame(self, frame: int):
        self._set_frame(frame)
        self.reference_frame = self.frame
        self.reference_time = monotonic()

    def _rewind(self) -> None:
        self._pause()
        self._set_frame(0, follow=True)

    def _step_frame(self, direction: int) -> None:
        self._pause()
        self._set_frame(self.frame + direction, follow=True)

    def toggle_play(self):
        if self.timer.isActive():
            self._pause()
            return
        if self.frame == self._playback_program().frame_count - 1:
            self._set_frame(0, follow=True)
        self.reference_frame = self.frame
        self.reference_time = monotonic()
        self.timer.start()
        self.play_button.setText("暂停")
        self.play_button.setIcon(tool_icon("pause", dark=True))

    def _pause(self):
        self.timer.stop()
        self.play_button.setText("播放")
        self.play_button.setIcon(tool_icon("play", dark=True))

    def _tick(self):
        program = self._playback_program()
        frame = self.reference_frame + int((monotonic() - self.reference_time) * program.fps)
        if frame >= program.frame_count:
            if self.loop.isChecked():
                frame %= program.frame_count
            else:
                self._pause()
                frame = program.frame_count - 1
        if frame != self.frame:
            self._set_frame(frame, follow=True)

    def _update_title(self):
        self.undo_action.setEnabled(self.history.index > 0)
        self.redo_action.setEnabled(self.history.index < len(self.history.entries))
        marker = " *" if self.dirty else ""
        self._update_project_status()
        self._update_player_badge()
        self.setWindowTitle(f"{self.project.name}{marker} — 光序 LUXFLOW")

    def _update_project_status(self) -> None:
        self.project_label.setText(self.project.name)
        self.project_label.setToolTip(str(self.path) if self.path is not None else self.project.name)
        self.project_count.setText(f"{len(self.project.layout.points):,} 颗灯珠  ·  {len(self.project.layout.players)} 台播放器")
        self.project_dot.setToolTip("工程有未保存修改" if self.dirty else "工程已保存" if self.path else "新工程")
        set_tone(self.project_dot, "warning" if self.dirty else "success" if self.path else "muted")

    def _update_player_badge(self) -> None:
        count = sum(not player.confirmed for player in self.project.layout.players)
        button = self.workspace_switcher.buttons[PLAYERS_PAGE]
        self.pending_badge.setText(str(count))
        self.pending_badge.setVisible(bool(count))
        button.setToolTip(f"{count} 台播放器待确认" if count else "播放器设置")
        if button.property("hasBadge") != bool(count):
            button.setProperty("hasBadge", bool(count))
            button.style().unpolish(button)
            button.style().polish(button)
            button.updateGeometry()

    def _mark_dirty(self, kind="content", affected=None):
        checkpoint = self.history.checkpoint
        self.history.record(kind, affected)
        if self.history.checkpoint is not checkpoint:
            self.ai_panel.invalidate("工程已修改，请重新生成。")
        self.allow_close = False
        self.dirty = self.history.dirty
        self._update_title()

    def undo(self):
        self._restore_history(False)

    def redo(self):
        self._restore_history(True)

    def _restore_history(self, redo):
        if self.job is not None:
            return
        self.end_ai_preview()
        program_id = self._current_program().id
        frame = self.frame
        clip_ids = self.timeline.selected_ids
        primary = self.selected_clip
        kind = self.history.step(redo)
        if kind is None:
            return
        self.ai_panel.invalidate("工程已撤销或重做，请重新生成。")
        self._pause()
        self.dirty = self.history.dirty
        self.allow_close = False
        if kind not in ("content", "all"):
            self.layout_editor.restore_edit(kind)
            self.player_settings.restore_edit(kind)
            self._refresh_layout_change(kind)
            if kind == "layout_name":
                self._refresh_layout_summary()
            self._update_title()
            return
        if kind == "all":
            self._sync_layout_widgets()
        self._refresh_library()
        self._refresh_preview(layout=kind == "all", assets=True, request=False)
        self._refresh_programs(program_id)
        current = self._current_program()
        if current.id == program_id:
            remaining = [clip.id for clip in current.clips if clip.id in clip_ids]
            if remaining:
                self._clip_selected(primary if primary in remaining else remaining[0], remaining)
            self._set_frame(frame)
        self._update_title()

    def rename_project(self):
        name = self._prompt_text("重命名工程", "工程名称", self.project.name)
        if name and name != self.project.name:
            self.project.name = name
            self._mark_dirty()
            self._update_title()

    def _prompt_text(self, title: str, label: str, initial: str) -> str:
        dialog = FramelessDialog(self, resizable=False)
        dialog.setWindowTitle(title)
        content = QWidget()
        form = QFormLayout(content)
        field = QLineEdit(initial)
        field.setMinimumWidth(250)
        field.selectAll()
        form.addRow(label, field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        dialog.set_client_widget(content)
        field.setFocus(Qt.FocusReason.OtherFocusReason)
        return field.text().strip() if dialog.exec() == QDialog.DialogCode.Accepted else ""

    def _start_job(self, title: str, task, on_success, *, cancellable=False):
        if self.job is not None:
            return
        self.end_ai_preview()
        self._pause()
        self.job = FileJob(task, self)
        self.job_success = on_success
        self.job_title = title
        progress = QProgressDialog(title, "取消", 0, 0, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        if cancellable:
            progress.canceled.connect(self.job.stop_requested.set)
        else:
            progress.setCancelButton(None)
        self.progress_dialog = progress
        self.job.progress.connect(self._job_progress)
        self.job.finished.connect(self._finish_job)
        progress.show()
        self.job.start()

    def _job_progress(self, done: int, total: int, stage: str = ""):
        if self.progress_dialog is not None and total:
            if stage:
                self.progress_dialog.setLabelText(f"{self.job_title} · {stage}")
            self.progress_dialog.setRange(0, 1000)
            self.progress_dialog.setValue(min(1000, done * 1000 // total))

    def _finish_job(self):
        job, self.job = self.job, None
        progress, self.progress_dialog = self.progress_dialog, None
        callback = self.job_success
        title = self.job_title
        progress.close()
        progress.deleteLater()
        job.deleteLater()
        if job.error is not None:
            QMessageBox.warning(self, f"{title}失败", job.error)
        elif job.cancelled:
            self.statusBar().showMessage("操作已取消。", 4500)
        else:
            callback(job.output)

    def _before_discard(self, proceed):
        if not self.dirty:
            proceed()
            return
        choice = QMessageBox.question(
            self, "保存工程", f"是否保存对「{self.project.name}」的修改？",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Save:
            self._save_to(self.path, proceed)
        elif choice == QMessageBox.StandardButton.Discard:
            proceed()

    def new(self):
        self._before_discard(lambda: self._replace_project(new_project(), None))

    def new_chassis(self):
        def create():
            self._replace_project(new_project(), None)
            draft = validate_reply({"mode": "template", "template": "chassis", "message": "汽车底盘能量流"},
                                   self.ai_edit_context())
            self.apply_ai_program(draft)
            self.statusBar().showMessage("已从本机模板新建四个节目。连接实物前，请核对播放器和接线。", 8000)

        if self.job is None:
            self._before_discard(create)

    def _replace_project(self, project: Project, path: Path | None):
        self.ai_panel.invalidate(clear_chat=True)
        self.project, self.path = project, path
        self._copied_clips = ()
        self.timeline.clipboard_available = False
        if not self.project.programs:
            self.project.programs.append(Program())
        self.history = DocumentHistory(project)
        self.dirty = False
        self.allow_close = False
        self.timeline.solo_groups.clear()
        self._sync_layout_widgets()
        self.timeline_scroll.horizontalScrollBar().setValue(0)
        self._refresh_library()
        self._refresh_preview(layout=True, assets=True, request=False)
        self._refresh_programs()
        self.pages.setCurrentIndex(EFFECTS_PAGE if path is not None or project.layout.points else LAYOUT_PAGE)
        self._update_title()
        message = f"已打开 {path.name}" if path else "已新建工程。"
        if self._missing_video_ids:
            self.library_tabs.setCurrentIndex(1)
            message += f" · {len(self._missing_video_ids)} 个视频文件缺失，可在素材库中重新定位。"
        self.statusBar().showMessage(message, 6500)

    def _sync_layout_widgets(self):
        layout = self.project.layout
        self._stage_geometry_pending = False
        with QSignalBlocker(self.layout_editor):
            self.layout_editor.set_layout(layout)
        self.layout_name.setText(layout.name)
        self.preview_canvas.set_layout(layout)
        self.player_settings.set_layout(layout)
        if self.ai_in_players:
            self.ai_panel.refresh_selection()
        self._update_project_status()
        self._update_player_badge()

    def open(self):
        filters = (f"光序 LUXFLOW 文件 (*.luxproj *.luxmap *.luxplay *.ledc);;{PROJECT_FILTER};;{MAP_FILTER}"
                   f";;{PLAYBACK_FILTER};;设备节目文件 (*.ledc)")
        selected, _ = QFileDialog.getOpenFileName(self, "打开灯光文件", self._folder(), filters)
        if selected:
            self.open_path(Path(selected))

    def open_path(self, path: Path):
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix == ".luxproj":
            self._before_discard(lambda: self._start_job(
                "打开工程", lambda _cancel, _progress: load_project(path),
                lambda result: self._replace_project(result, path),
            ))
        elif suffix == ".luxmap":
            path = path.resolve()
            for document in self.hardware_documents:
                if document.path == path:
                    document.raise_()
                    document.activateWindow()
                    return
            self._start_job("打开布灯图", lambda _cancel, _progress: read_map(path),
                            lambda layout: self._show_hardware_document(layout, path))
        elif suffix in (".luxplay", ".ledc"):
            self._open_player(path)
        else:
            QMessageBox.warning(self, "打开文件", "请选择 .luxproj、.luxmap、.luxplay 或 .ledc 文件。")

    def _open_player(self, path: Path):
        ledc = path.suffix.lower() == ".ledc"

        def read_player(cancel, progress):
            reader = LEDCReader(path) if ledc else PlaybackReader(path)
            try:
                reader.verify(progress=progress, cancel=cancel)
            except Exception:
                reader.close()
                raise
            return reader

        def present(reader):
            player = PlaybackDialog(path, reader, self)
            self.playback_dialogs.add(player)
            player.finished.connect(lambda _code: self.playback_dialogs.discard(player))
            player.show()

        self._start_job("校验 LEDC 设备节目" if ledc else "校验播放文件", read_player, present, cancellable=True)

    def save(self):
        self._save_to(self.path)

    def save_as(self):
        self._save_to(None)

    def _save_to(self, path: Path | None, proceed=None):
        self._rename_layout()
        if path is None:
            path = self._choose_destination("保存工程", self.project.name, ".luxproj", PROJECT_FILTER)
        if path is None:
            return
        self.history.end_gesture()
        self.history.record("all")
        checkpoint = self.history.checkpoint
        snapshot = deepcopy(self.project)

        def saved(migrated: dict[str, Path]):
            self.path = path
            if migrated:
                for asset in self.project.assets:
                    if asset.embedded and asset.id in migrated:
                        asset.path = migrated[asset.id]
                        asset.embedded = False
                self._refresh_library()
                self._refresh_preview(assets=True)
                self.history.migrate_assets(migrated)
            self.history.mark_saved(checkpoint)
            self.dirty = self.history.dirty
            self._update_title()
            message = f"已保存 {path.name}"
            if migrated:
                message += f" · 已提取 {len(migrated)} 个视频并改为路径引用。"
            self.statusBar().showMessage(message, 6500)
            if proceed is not None and not self.dirty:
                proceed()

        self._start_job("保存工程", lambda _cancel, _progress: save_project(path, snapshot), saved)

    def _folder(self):
        if self.path is not None:
            return str(self.path.parent)
        return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)

    def collect_project_media(self):
        selected = QFileDialog.getExistingDirectory(self, "选择工程和素材的收集位置", self._folder())
        if not selected:
            return
        self._rename_layout()
        snapshot = deepcopy(self.project)

        def finished(result):
            message = f"工程副本：{result.path}\n已收集 {result.media_count} 个素材文件。"
            if result.missing_assets:
                message += "\n\n以下素材缺失，可在副本的素材库中重新定位：\n" + "\n".join(
                    f"{asset.name}  ·  {asset.path}" for asset in result.missing_assets)
            QMessageBox.information(self, "工程收集完成", message)

        self._start_job("收集工程和素材", lambda cancel, _progress: collect_project(selected, snapshot, cancel=cancel),
                        finished, cancellable=True)

    def _choose_destination(self, title: str, suggested_name: str, suffix: str, kind: str):
        stem = self._file_stem(suggested_name)
        suggested_path = Path(self._folder()) / f"{stem}{suffix}"
        selected, _ = QFileDialog.getSaveFileName(self, title, str(suggested_path), kind)
        if not selected:
            return None
        path = Path(selected)
        return path if path.suffix.lower() == suffix else path.with_name(path.name + suffix)

    @staticmethod
    def _file_stem(name: str) -> str:
        return "".join(ch if ch not in '<>:"/\\|?*' and ord(ch) >= 32 else "_" for ch in name).rstrip(". ") or "灯光"

    def import_video(self):
        selected, _ = QFileDialog.getOpenFileName(self, "导入视频", self._folder(), ASSET_FILTER)
        if not selected:
            return
        path = Path(selected)

        def read_video(_cancel, _progress):
            source = path.resolve()
            return Asset(id=new_id(), name=path.name, path=source, **probe_video(source))

        def added(asset):
            self.project.assets.append(asset)
            self._mark_dirty()
            self._refresh_library(asset.id)
            self.library_tabs.setCurrentIndex(1)
            self._refresh_preview(assets=True)
            self.statusBar().showMessage(f"已引用视频 {asset.name}", 4500)

        self._start_job("导入视频", read_video, added)

    def relink_video(self):
        asset = self._selected_video()
        if asset is None:
            return
        start = str(asset.path) if _video_file_available(asset) and not asset.embedded else self._folder()
        selected, _ = QFileDialog.getOpenFileName(self, "重新定位视频", start, ASSET_FILTER)
        if not selected:
            return
        minimum_duration = max((
            clip.source_in_ms + clip.duration_in(program.duration_ms)
            for program in self.project.programs for clip in program.clips
            if clip.kind == "video" and clip.source == asset.id
        ), default=0)

        def read_video(_cancel, _progress):
            source = Path(selected).resolve()
            metadata = probe_video(source)
            if metadata["duration_ms"] < minimum_duration:
                raise ValueError(f"新视频时长不足以覆盖已有片段，素材至少需要 {time_label(minimum_duration)}。")
            return replace(asset, path=source, embedded=False, **metadata)

        def relinked(replacement):
            self.project.assets[self.project.assets.index(asset)] = replacement
            self._refresh_library(asset.id)
            self._clips_changed(refresh_details=True, assets=True)
            self.statusBar().showMessage(f"已重新定位视频 {asset.name}", 4500)

        self._start_job("重新定位视频", read_video, relinked)

    def delete_video(self):
        asset = self._selected_video()
        if asset is None:
            return
        used_by = {
            program.id: {clip.id for clip in program.clips if clip.kind == "video" and clip.source == asset.id}
            for program in self.project.programs
        }
        affected_programs = sum(bool(clips) for clips in used_by.values())
        affected_clips = sum(map(len, used_by.values()))
        message = f"从当前工程移除「{asset.name}」的视频引用？"
        if affected_clips:
            message += f"\n同时删除 {affected_programs} 个节目中的 {affected_clips} 个引用片段。"
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        answer = QMessageBox.question(self, "删除视频素材", message, buttons, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        current = self._current_program()
        if self.selected_clip in used_by[current.id]:
            self.selected_clip = None
        for program in self.project.programs:
            if removed := used_by[program.id]:
                program.clips[:] = [clip for clip in program.clips if clip.id not in removed]
        self.project.assets.remove(asset)
        self._refresh_library()
        self._clips_changed(refresh_details=True, assets=True)
        self.statusBar().showMessage("已删除视频素材。保存工程后生效。", 4500)

    def show_layout(self):
        self._show_map_window(self.project.layout)

    def new_hardware_document(self):
        self._show_hardware_document(Layout())

    def _show_hardware_document(self, layout: Layout, path: Path | None = None):
        document = HardwareDocument(layout, path, self)
        self.hardware_documents.add(document)
        document.finished.connect(lambda _code: self.hardware_documents.discard(document))
        document.show()

    def import_layout(self):
        selected, _ = QFileDialog.getOpenFileName(self, "导入布灯图到工程", self._folder(), MAP_FILTER)
        if not selected:
            return
        path = Path(selected)

        def imported(layout):
            current = self.project.layout
            if current.points or current.players:
                choice = QMessageBox.question(self, "更换工程布灯图", f"用「{layout.name}」替换当前工程的布灯和播放器配置？",
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                              QMessageBox.StandardButton.Cancel)
                if choice != QMessageBox.StandardButton.Yes:
                    return
            self.project.layout = layout
            self._sync_layout_widgets()
            self._mark_dirty("layout")
            self._refresh_timeline()
            self._rebuild_details()
            self._refresh_preview(layout=True)
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            self.statusBar().showMessage(f"已导入布灯图 {path.name}", 6000)

        self._start_job("导入布灯图", lambda _cancel, _progress: read_map(path), imported)

    def _show_map_window(self, layout):
        dialog = open_layout_viewer(layout, self)
        if dialog is not None:
            self.map_dialogs.add(dialog)
            dialog.finished.connect(lambda _code: self.map_dialogs.discard(dialog))

    def export_map(self):
        self._rename_layout()
        path = self._choose_destination("导出布灯图", self.project.layout.name, ".luxmap", MAP_FILTER)
        if path is None:
            return
        layout = deepcopy(self.project.layout)
        self._start_job(
            "导出布灯图", lambda _cancel, _progress: write_map(path, layout),
            lambda _result: self.statusBar().showMessage(f"已导出 {path.name}", 6000),
        )

    def export_tf_current(self):
        self._export_tf([self._current_program().id])

    def export_tf_package(self):
        order = ProgramOrderDialog(self.project.programs, self, players=self.project.layout.players)
        if order.exec() == QDialog.DialogCode.Accepted:
            self._export_tf(order.ordered_ids())

    def _export_tf(self, program_ids):
        if not self._check_export_groups(program_ids) or not self._check_export_media(program_ids) or not self._check_tf_wiring():
            return
        selected = QFileDialog.getExistingDirectory(self, "选择 TF 播放文件的导出位置", self._folder())
        if not selected:
            return
        folder = Path(selected)
        stem = f"{self._file_stem(self.project.name)}-TF-LEDC"
        path = folder / stem
        number = 2
        while path.exists():
            path = folder / f"{stem}-{number}"
            number += 1
        self._start_tf_export(path, program_ids)

    def _show_compression_summary(self, result: ExportSummary):
        self.statusBar().showMessage(f"已导出 {result.path}", 9000)
        dialog = FramelessDialog(self, resizable=False)
        dialog.setWindowTitle("TF 无损压缩导出完成")
        content = QWidget()
        form = QFormLayout(content)
        path = hint(str(result.path))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("导出目录", path)
        form.addRow("未压缩参考大小", QLabel(f"{result.original_bytes:,} 字节"))
        form.addRow("压缩后大小 (.ledc)", QLabel(f"{result.output_bytes:,} 字节"))
        form.addRow("节省空间", QLabel(f"{result.saved_percent:.2f}%"))
        form.addRow("导出耗时", QLabel(f"{result.seconds:.2f} 秒"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.accepted.connect(dialog.accept)
        form.addRow(buttons)
        dialog.set_client_widget(content)
        dialog.exec()

    def _start_tf_export(self, path, program_ids):
        snapshot = deepcopy(self.project)
        by_id = {program.id: program for program in snapshot.programs}
        programs = [by_id[program_id] for program_id in program_ids]

        def render_to_file(cancel, progress):
            compiled = compile_layout(snapshot.layout)
            has_video = any(clip.kind == "video" for program in programs for clip in program.clips)
            video = VideoSource(snapshot.assets, cancel=cancel) if has_video else None
            try:
                return export_ledc(
                    path, snapshot, programs,
                    lambda program, index: render_frame(program, index, compiled, video),
                    stage_progress=progress, cancel=cancel,
                )
            finally:
                if video is not None:
                    video.close()

        self._start_job("导出 TF 播放文件", render_to_file, self._show_compression_summary, cancellable=True)

    def _check_export_groups(self, program_ids):
        selected = [p for p in self.project.programs if p.id in program_ids]
        if missing_groups(self.project.layout, selected):
            self.pages.setCurrentIndex(EFFECTS_PAGE)
            self._show_group_issues()
            return False
        return True

    def _check_export_media(self, program_ids) -> bool:
        selected = set(program_ids)
        used = {clip.source for program in self.project.programs if program.id in selected
                for clip in program.clips if clip.kind == "video"}
        missing = [asset for asset in self.project.assets if asset.id in used and not _video_file_available(asset)]
        if not missing:
            return True
        self.pages.setCurrentIndex(EFFECTS_PAGE)
        self.library_tabs.setCurrentIndex(1)
        self._refresh_library(missing[0].id)
        self._refresh_timeline()
        self._rebuild_details()
        names = "、".join(asset.name for asset in missing[:5])
        if len(missing) > 5:
            names += f"等 {len(missing)} 个文件"
        QMessageBox.warning(self, "缺失视频素材", f"所选节目引用的视频文件缺失。\n{names}\n请在视频素材库中重新定位。")
        return False

    def _check_tf_wiring(self):
        layout = self.project.layout
        issues = hardware_wiring_issues(layout, require_confirmed=True)
        if not issues:
            return True
        self.pages.setCurrentIndex(PLAYERS_PAGE if layout.points and not any(i.point_ids for i in issues)
                                   else LAYOUT_PAGE)
        self.layout_editor.show_wiring_diagnostics(issues)
        return False

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
            self.statusBar().showMessage("请等待当前文件操作完成。", 4500)
            return
        if self.dirty and not self.allow_close:
            event.ignore()

            def close_saved():
                self.allow_close = True
                QTimer.singleShot(0, self.close)

            self._before_discard(close_saved)
            return
        self._pause()
        for document in tuple(self.hardware_documents):
            if not document.close():
                self.allow_close = False
                event.ignore()
                return
        for dialog in tuple(self.playback_dialogs | self.map_dialogs):
            dialog.close()
        self.ai_panel.client.cancel()
        self.preview_worker.shutdown()
        super().closeEvent(event)
