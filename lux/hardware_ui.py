"""Player settings and standalone hardware layout documents."""

from collections import Counter
from itertools import permutations
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStyle, QStyledItemDelegate, QTabWidget, QVBoxLayout,
    QWidget,
)

from .chrome import ElidedLabel, FramelessDialog, WrappingToolbar, set_tone
from .formats import write_map
from .hardware import port_points, valid_player_number
from .history import DocumentHistory
from .layout_ui import LayoutEditor, open_layout_viewer, output_color, port_load_tone
from .layout_icons import tool_icon
from .models import MAX_PORT_PIXELS, PORT_COUNT, Layout, PlayerConfig, PortConfig

MAP_FILTER = "灯光布灯图 (*.luxmap)"
_CONFIRMED = Qt.ItemDataRole.UserRole
_USED = _CONFIRMED + 1
_NUMBER = _USED + 1
_NAME = _NUMBER + 1


class _DeviceDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(216, 68)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(0, 2, -2, -3)
        active = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(QColor("#356158" if active else "#293442"))
        painter.setBrush(QColor("#203b36" if active else "#1e2733" if hovered else "#111820"))
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#aef6da" if index.data(_CONFIRMED) else "#f4cd8a"))
        painter.drawEllipse(QPointF(rect.right() - 13, rect.top() + 17), 3.8, 3.8)
        badge = QRectF(rect.left() + 10, rect.top() + 14, 35, 33)
        painter.setBrush(QColor("#2d5145" if active else "#1e2733"))
        painter.drawRoundedRect(badge, 6, 6)
        numeric = QFont("Consolas")
        numeric.setPixelSize(12)
        painter.setFont(numeric)
        painter.setPen(QColor("#aef6da" if active else "#c5d0dc"))
        number = painter.fontMetrics().elidedText(index.data(_NUMBER) or "", Qt.TextElideMode.ElideRight, 32)
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, number)
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#edf3f6"))
        title = rect.adjusted(55, 7, -23, -28)
        name = painter.fontMetrics().elidedText(index.data(_NAME) or "", Qt.TextElideMode.ElideRight, round(title.width()))
        painter.drawText(title, Qt.AlignmentFlag.AlignVCenter, name)
        painter.setPen(QColor("#9aaabb"))
        painter.drawText(rect.adjusted(55, 29, -10, -7), Qt.AlignmentFlag.AlignVCenter,
                         f"{index.data(_USED) or 0:,} 颗已布灯")
        painter.restore()


class _PortCard(QFrame):
    def __init__(self, row: int):
        super().__init__()
        self.setObjectName("subcard")
        self.setMinimumHeight(220)
        self.setMaximumHeight(253)
        self._color = ""
        self._load_color = None
        body = QVBoxLayout(self)
        body.setContentsMargins(14, 13, 14, 12)
        body.setSpacing(10)
        title = QHBoxLayout()
        self.dot = QFrame()
        self.dot.setFixedSize(9, 9)
        title.addWidget(self.dot)
        channel = QLabel(f"DATA{row + 1}")
        channel.setObjectName("channelName")
        title.addWidget(channel)
        title.addStretch()
        self.usage = QLabel()
        self.usage.setObjectName("loadBadge")
        self.port_state = QLabel()
        self.port_state.setObjectName("kindPill")
        title.addWidget(self.port_state)
        body.addLayout(title)
        self.load = QProgressBar()
        self.load.setObjectName("portLoad")
        self.load.setTextVisible(False)
        self.load.setRange(0, 1000)
        self.load.setFixedHeight(6)

        fields = QGridLayout()
        fields.setHorizontalSpacing(10)
        fields.setVerticalSpacing(5)
        self.capacity = QSpinBox()
        self.capacity.setRange(0, MAX_PORT_PIXELS)
        self.capacity.setKeyboardTracking(False)
        self.pixel_type = QComboBox()
        self.pixel_type.addItems(["RGB", "RGBW"])
        self.order = QComboBox()
        self.order.setObjectName("numericChoice")
        for index, (label, control) in enumerate((
            ("灯珠数量", self.capacity), ("像素类型", self.pixel_type), ("色序", self.order),
        )):
            title = QLabel(label)
            title.setObjectName("secondary")
            title.setBuddy(control)
            fields.setColumnStretch(index, 1)
            fields.addWidget(title, 0, index)
            fields.addWidget(control, 1, index)
        self.capacity.setToolTip("灯珠数量为 0 时停用该端口")
        body.addLayout(fields)
        body.addStretch()
        load_header = QHBoxLayout()
        load_label = QLabel("端口使用量")
        load_label.setObjectName("secondary")
        load_header.addWidget(load_label, 1)
        load_header.addWidget(self.usage)
        body.addLayout(load_header)
        body.addWidget(self.load)
        self.white = QCheckBox("RGBW 自动提白")
        body.addWidget(self.white)
        self.rgb_hint = QLabel("RGB 灯珠")
        self.rgb_hint.setObjectName("secondary")
        body.addWidget(self.rgb_hint)

    def set_color(self, color: str) -> None:
        if color != self._color:
            self._color = color
            self.dot.setStyleSheet(f"background: {color}; border-radius: 4px;")

    def set_load(self, used: int, capacity: int, maximum: int) -> None:
        tone = port_load_tone(used, capacity, maximum)
        set_tone(self.usage, tone)
        self.port_state.setText("启用" if capacity else "停用")
        set_tone(self.port_state, "success" if capacity else "muted")
        self.usage.setText(f"已布 {used:,} / {capacity:,} 颗" if capacity else f"停用 · {used:,} / 0")
        self.usage.setToolTip(f"最大已分配地址 {maximum}")
        self.load.setValue(min(1000, round(1000 * used / capacity)) if capacity else 1000 if used else 0)
        color = "#fb8e9d" if tone == "error" else self._color
        if color != self._load_color:
            self._load_color = color
            self.load.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}")

    def set_white_option(self, port: PortConfig) -> None:
        rgbw = port.pixel_type == "RGBW"
        with QSignalBlocker(self.white):
            self.white.setChecked(rgbw and port.extract_white)
            self.white.setEnabled(rgbw)
        self.white.setVisible(rgbw)
        self.rgb_hint.setVisible(not rgbw)


class _PortMatrix(QWidget):
    def __init__(self):
        super().__init__()
        self.cards = tuple(_PortCard(index) for index in range(PORT_COUNT))
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self._columns = 0
        self.set_columns(2)

    def set_columns(self, columns: int) -> None:
        if self._columns == columns:
            return
        self._columns = columns
        for card in self.cards:
            self.grid.removeWidget(card)
        for index, card in enumerate(self.cards):
            self.grid.addWidget(card, index // columns, index % columns)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1 if columns == 2 else 0)

    def cellWidget(self, row: int, column: int):
        """Expose each channel editor by its existing port and column address."""
        card = self.cards[row]
        return {2: card.capacity, 3: card.pixel_type, 4: card.order, 5: card.white}.get(column)


class PlayerSettings(QWidget):
    changed = Signal(str)

    def __init__(self, layout: Layout, parent=None, *, assistant_button=None, show_layout=None):
        super().__init__(parent)
        self.layout = layout
        self.devices = QListWidget()
        self.devices.setObjectName("deviceCards")
        self.devices.setMouseTracking(True)
        self.devices.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.devices.setItemDelegate(_DeviceDelegate(self.devices))
        self.devices.currentRowChanged.connect(self._show_player)
        self.title = ElidedLabel()
        self.title.setObjectName("deviceTitle")
        self.title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.title.setMinimumWidth(100)
        self.title.setMaximumWidth(380)
        self.device_number = QLabel()
        self.device_number.setObjectName("numberPill")
        self.capacity_hint = QLabel("LightNodeV2 · 四路输出")
        self.capacity_hint.setObjectName("secondary")
        self.edit_button = QPushButton("修改编号和名称")
        self.edit_button.clicked.connect(self._edit_player)
        self.delete_button = QPushButton("移除此播放器")
        self.delete_button.setProperty("role", "danger")
        self.delete_button.clicked.connect(self._remove_player)
        self.confirm_button = QPushButton("确认迁移配置")
        self.confirm_button.setProperty("role", "primary")
        self.confirm_button.clicked.connect(self._confirm_player)
        self.table = _PortMatrix()
        for index, card in enumerate(self.table.cards):
            card.capacity.valueChanged.connect(lambda value, row=index: self._set_port(row, "pixel_count", value))
            card.pixel_type.currentTextChanged.connect(lambda value, row=index: self._set_type(row, value))
            card.order.currentTextChanged.connect(lambda value, row=index: self._set_port(row, "color_order", value))
            card.white.toggled.connect(lambda value, row=index: self._set_port(row, "extract_white", value))

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)
        side_card = QFrame()
        side_card.setObjectName("panel")
        self.device_sidebar = side_card
        side_card.setFixedWidth(248)
        sidebar = QVBoxLayout(side_card)
        sidebar.setContentsMargins(10, 10, 10, 10)
        sidebar.setSpacing(9)
        side_top = QHBoxLayout()
        label = QLabel("播放器")
        label.setObjectName("panelTitle")
        side_top.addWidget(label, 1)
        add = QPushButton("")
        add.setIcon(tool_icon("plus", dark=True))
        add.setAccessibleName("添加播放器")
        add.setToolTip("添加播放器")
        add.setProperty("role", "primary")
        add.clicked.connect(self.add_player)
        side_top.addWidget(add)
        sidebar.addLayout(side_top)
        self.devices.setMaximumHeight(304)
        sidebar.addWidget(self.devices, 1)
        constraints = QFrame()
        constraints.setObjectName("subcard")
        limits = QVBoxLayout(constraints)
        limits.setContentsMargins(9, 8, 9, 8)
        label = QLabel("工程配置 · LightNodeV2")
        label.setObjectName("panelTitle")
        limits.addWidget(label)
        bounds = QLabel(f"单路最多 {MAX_PORT_PIXELS} 颗。数量设为 0 时停用该路。TF 文件按设备编号分目录。")
        bounds.setObjectName("secondary")
        bounds.setWordWrap(True)
        limits.addWidget(bounds)
        sidebar.addWidget(constraints)
        sidebar.addStretch(2)
        root.addWidget(side_card)

        detail_card = QFrame()
        detail_card.setObjectName("panel")
        detail_shell = QVBoxLayout(detail_card)
        detail_shell.setContentsMargins(1, 1, 1, 1)
        scroll = QScrollArea()
        scroll.setObjectName("flatScroll")
        scroll.viewport().setObjectName("scrollViewport")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("scrollBody")
        scroll.setWidget(content)
        detail_shell.addWidget(scroll)
        settings = QVBoxLayout(content)
        settings.setContentsMargins(14, 13, 14, 13)
        settings.setSpacing(12)
        leading, trailing = QWidget(), QWidget()
        identity = QVBoxLayout(leading)
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(3)
        name = QHBoxLayout()
        name.addWidget(self.title)
        name.addWidget(self.device_number)
        name.addStretch()
        identity.addLayout(name)
        identity.addWidget(self.capacity_hint)
        actions = QHBoxLayout(trailing)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.delete_button)
        if assistant_button is not None:
            actions.addWidget(assistant_button)
        settings.addWidget(WrappingToolbar(leading, trailing))
        divider = QFrame()
        divider.setObjectName("sectionDivider")
        divider.setFixedHeight(1)
        settings.addWidget(divider)

        self.confirmation = QFrame()
        self.confirmation.setObjectName("migrationNotice")
        confirmation = QHBoxLayout(self.confirmation)
        confirmation.setContentsMargins(10, 8, 10, 8)
        warning = QVBoxLayout()
        warning.setSpacing(2)
        title = QLabel("待确认迁移配置")
        title.setObjectName("migrationTitle")
        warning.addWidget(title)
        note = QLabel("导出 TF 前请核对现场每路灯珠数量、像素类型和色序。")
        note.setObjectName("secondary")
        note.setWordWrap(True)
        warning.addWidget(note)
        confirmation.addLayout(warning, 1)
        confirmation.addWidget(self.confirm_button)
        settings.addWidget(self.confirmation)
        settings.addWidget(self.table)
        self.capacity_status = QLabel()
        self.capacity_status.setObjectName("capacityStatus")
        footer = QHBoxLayout()
        footer.addWidget(self.capacity_status, 1)
        if show_layout is not None:
            locate = QPushButton("布灯图")
            locate.setIcon(tool_icon("workspace_layout"))
            locate.clicked.connect(show_layout)
            footer.addWidget(locate)
        settings.addLayout(footer)
        settings.addStretch()
        root.addWidget(detail_card, 1)
        self.set_layout(layout)

    def resizeEvent(self, event) -> None:
        width = event.size().width()
        sidebar = 248 if width >= 850 else 176
        self.device_sidebar.setFixedWidth(sidebar)
        self.table.set_columns(2 if width - sidebar >= 548 else 1)
        super().resizeEvent(event)

    def set_layout(self, layout: Layout) -> None:
        self.layout = layout
        self._refresh_list(0)

    def restore_edit(self, kind: str) -> None:
        if kind in ("all", "layout", "settings", "devices", "wiring"):
            self._refresh_list(max(0, self.devices.currentRow()))

    def refresh_usage(self) -> None:
        routes = port_points(self.layout)
        totals = Counter()
        for (number, port), points in routes.items():
            if port is not None:
                totals[number] += len(points)
        for row, device in enumerate(self.layout.players):
            item = self.devices.item(row)
            if item is not None:
                item.setData(_USED, totals[device.number.casefold()])
        player = self._player()
        if player is None:
            return
        for row, card in enumerate(self.table.cards):
            points = routes.get((player.number.casefold(), row + 1), ())
            card.set_load(len(points), player.ports[row].pixel_count, max((p.index for p in points), default=0))
        over_capacity = any(card.usage.property("tone") == "error" for card in self.table.cards)
        self.capacity_status.setText("端口容量异常，请核对灯位地址" if over_capacity else "端口容量检查通过")
        set_tone(self.capacity_status, "error" if over_capacity else "success")

    def _player(self) -> PlayerConfig | None:
        row = self.devices.currentRow()
        return self.layout.players[row] if 0 <= row < len(self.layout.players) else None

    def _refresh_list(self, row: int) -> None:
        with QSignalBlocker(self.devices):
            self.devices.clear()
            for player in self.layout.players:
                item = QListWidgetItem(f"{player.number} · {player.name}")
                item.setData(_NUMBER, player.number)
                item.setData(_NAME, player.name)
                item.setData(_CONFIRMED, player.confirmed)
                item.setToolTip(f"{player.number} · {player.name} · {'已确认' if player.confirmed else '待确认'}")
                self.devices.addItem(item)
            self.devices.setCurrentRow(min(row, len(self.layout.players) - 1))
        self.devices.setFixedHeight(min(304, max(70, 68 * self.devices.count() + 2)))
        self._show_player(self.devices.currentRow())

    def _show_player(self, _row: int) -> None:
        player = self._player()
        self.title.setText(player.name if player else "添加播放器以配置四路输出")
        self.title.setToolTip(player.name if player else "")
        self.device_number.setText(f"#{player.number}" if player else "")
        self.device_number.setVisible(player is not None)
        self.edit_button.setVisible(player is not None)
        self.delete_button.setVisible(player is not None)
        self.table.setVisible(player is not None)
        self.capacity_hint.setVisible(player is not None)
        self.capacity_status.setVisible(player is not None)
        self.confirmation.setVisible(player is not None and not player.confirmed)
        if player is None:
            return
        for channel, (card, port) in enumerate(zip(self.table.cards, player.ports), 1):
            card.set_color(output_color(self.devices.currentRow(), channel))
            with QSignalBlocker(card.capacity), QSignalBlocker(card.pixel_type):
                card.capacity.setValue(port.pixel_count)
                card.pixel_type.setCurrentText(port.pixel_type)
            self._fill_orders(card.order, port.pixel_type, port.color_order)
            card.set_white_option(port)
        self.refresh_usage()

    @staticmethod
    def _fill_orders(combo: QComboBox, pixel_type: str, selected: str) -> None:
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItems(["".join(order) for order in permutations(pixel_type)])
            combo.setCurrentText(selected)

    def _set_type(self, row: int, pixel_type: str) -> None:
        player = self._player()
        if player is None:
            return
        port = player.ports[row]
        port.pixel_type = pixel_type
        port.color_order = port.color_order.replace("W", "") + ("W" if pixel_type == "RGBW" else "")
        card = self.table.cards[row]
        self._fill_orders(card.order, pixel_type, port.color_order)
        card.set_white_option(port)
        self.changed.emit("settings")

    def _set_port(self, row: int, field: str, value) -> None:
        player = self._player()
        if player is not None:
            setattr(player.ports[row], field, value)
            if field == "pixel_count":
                self.refresh_usage()
            self.changed.emit("settings")

    def add_player(self) -> None:
        used = {p.number.casefold() for p in self.layout.players}
        used.update(p.controller.strip().casefold() for p in self.layout.points)
        number = next(str(i) for i in range(1, len(used) + 2) if str(i) not in used)
        self.layout.players.append(PlayerConfig(number=number, name=f"播放器 {number}"))
        self._refresh_list(len(self.layout.players) - 1)
        self.changed.emit("devices")

    def _edit_player(self) -> None:
        player = self._player()
        if player is None:
            return
        dialog = FramelessDialog(self, resizable=False)
        dialog.setWindowTitle("修改播放器")
        content = QWidget()
        form = QFormLayout(content)
        dialog.set_client_widget(content)
        number = QLineEdit(player.number)
        number.setMaxLength(32)
        number.setToolTip("1–32 个英文字母、数字、下划线或连字符，以字母或数字开头")
        name = QLineEdit(player.name)
        form.addRow("设备编号", number)
        form.addRow("名称", name)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def accept() -> None:
            label = number.text().strip()
            duplicate = any(other is not player and other.number.casefold() == label.casefold()
                            for other in self.layout.players)
            if not valid_player_number(label) or not name.text().strip() or duplicate:
                QMessageBox.warning(dialog, "修改播放器", "请填写名称及唯一的设备编号。编号用英文字母、数字、下划线或连字符。")
                return
            dialog.accept()

        buttons.accepted.connect(accept)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            old = player.number.casefold()
            player.number, player.name = number.text().strip(), name.text().strip()
            for point in self.layout.points:
                if point.controller.strip().casefold() == old:
                    point.controller = player.number
            self._refresh_list(self.devices.currentRow())
            self.changed.emit("wiring")

    def _remove_player(self) -> None:
        player = self._player()
        if player is None:
            return
        if QMessageBox.question(self, "移除播放器", f"移除「{player.name}」？相关灯位需要重新分配播放器。") != QMessageBox.StandardButton.Yes:
            return
        row = self.devices.currentRow()
        self.layout.players.remove(player)
        self._refresh_list(row)
        self.changed.emit("devices")

    def _confirm_player(self) -> None:
        player = self._player()
        if player is not None:
            player.confirmed = True
            self._refresh_list(self.devices.currentRow())
            self.changed.emit("settings")


class HardwareDocument(FramelessDialog):
    """An independently editable .luxmap and its four-channel player settings."""

    def __init__(self, layout: Layout, path: Path | None = None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1140, 710)
        self.layout = layout
        self.path = path
        self.dirty = False
        self.history = DocumentHistory(layout)
        self.editor = LayoutEditor(layout, on_print=self.show_print_view, on_save_as=lambda: self.save(save_as=True))
        self.players = PlayerSettings(layout)
        self.editor.changed.connect(self._layout_changed)
        self.players.changed.connect(self._settings_changed)

        save = QPushButton("保存")
        save.setProperty("role", "primary")
        save.clicked.connect(lambda: self.save())
        self.name = self.editor.name_field
        self.name.editingFinished.connect(self._rename)
        self.status = QLabel()
        self.status.setObjectName("secondary")
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.tabBar().setDrawBase(False)
        tabs.addTab(self.editor, "布灯图")
        tabs.addTab(self.players, "播放器设置")
        actions = QWidget()
        row = QHBoxLayout(actions)
        row.setContentsMargins(0, 0, 0, 0)
        self.undo_button = QPushButton("撤销")
        self.redo_button = QPushButton("重做")
        self.undo_button.clicked.connect(self.undo)
        self.redo_button.clicked.connect(self.redo)
        for button in (self.undo_button, self.redo_button, save):
            row.addWidget(button)
        tabs.setCornerWidget(actions)
        content = QWidget()
        panel = QVBoxLayout(content)
        panel.setContentsMargins(8, 5, 8, 8)
        panel.addWidget(tabs, 1)
        panel.addWidget(self.status)
        self.set_client_widget(content)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=lambda: self.save())
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self.undo)
        for key in QKeySequence.keyBindings(QKeySequence.StandardKey.Redo):
            QShortcut(key, self, activated=self.redo)
        self._update_title()

    def _rename(self) -> None:
        name = self.name.text().strip() or self.layout.name
        self.name.setText(name)
        if name != self.layout.name:
            self.layout.name = name
            self._mark_dirty("layout_name")

    def _layout_changed(self, kind="layout", affected=None) -> None:
        if kind in ("layout", "wiring"):
            self.players.refresh_usage()
        self._mark_dirty(kind, affected)

    def _settings_changed(self, kind="settings") -> None:
        self.editor.refresh_port_status()
        if kind in ("wiring", "devices"):
            self.editor.canvas.refresh_geometry()
        self._mark_dirty(kind)

    def _mark_dirty(self, kind, affected=None) -> None:
        self.history.record(kind, affected)
        self.dirty = self.history.dirty
        self._update_title()

    def undo(self) -> None:
        self._restore_history(False)

    def redo(self) -> None:
        self._restore_history(True)

    def _restore_history(self, redo) -> None:
        kind = self.history.step(redo)
        if kind is None:
            return
        self.editor.restore_edit(kind)
        self.players.restore_edit(kind)
        self.dirty = self.history.dirty
        self._update_title()

    def _update_title(self) -> None:
        self.undo_button.setEnabled(self.history.index > 0)
        self.redo_button.setEnabled(self.history.index < len(self.history.entries))
        self.setWindowTitle(f"{self.layout.name}{' *' if self.dirty else ''} — 硬件布灯图")
        self.status.setText(str(self.path) if self.path is not None else "未保存布灯图")

    def show_print_view(self):
        return open_layout_viewer(self.layout, self)

    def save(self, *, save_as: bool = False) -> bool:
        self._rename()
        path = self.path
        if path is None or save_as:
            suggested = str(path) if path is not None else "布灯图.luxmap"
            selected, _ = QFileDialog.getSaveFileName(self, "保存布灯图", suggested, MAP_FILTER)
            if not selected:
                return False
            path = Path(selected)
            if path.suffix.lower() != ".luxmap":
                path = path.with_name(path.name + ".luxmap")
        try:
            write_map(path, self.layout)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "保存布灯图失败", str(exc))
            return False
        self.path = path
        self.history.record("all")
        self.history.mark_saved()
        self.dirty = False
        self._update_title()
        return True

    def closeEvent(self, event) -> None:
        self._rename()
        if self.dirty:
            buttons = QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel
            choice = QMessageBox.question(self, "保存布灯图", f"是否保存「{self.layout.name}」的修改？",
                                          buttons, QMessageBox.StandardButton.Save)
            if choice == QMessageBox.StandardButton.Cancel or (choice == QMessageBox.StandardButton.Save and not self.save()):
                event.ignore()
                return
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.close()
        else:
            super().keyPressEvent(event)
