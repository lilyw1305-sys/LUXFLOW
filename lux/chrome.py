"""Shared custom title bar and window controls for the desktop editor."""

from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QIcon, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap, QPolygonF, QRegion, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QGridLayout, QHBoxLayout, QLabel, QMainWindow, QMenu, QMenuBar, QSizePolicy,
    QStyle, QStyleOption, QStylePainter, QToolButton, QVBoxLayout, QWidget,
)


@lru_cache(maxsize=1)
def application_icon() -> QIcon:
    icon = QIcon()
    background = QLinearGradient(0, 0, 64, 64)
    background.setColorAt(0, QColor("#153D50"))
    background.setColorAt(1, QColor("#071729"))
    # Each light ribbon bends upwards into a single, continuous beam.
    ribbons = (
        (8, 35, 56, 12, "#02BAAF", "#ACFFDD"),
        (10, 45, 54, 24, "#007DDE", "#51F9E4"),
        (13, 54, 49, 36, "#3557DF", "#23CEFF"),
    )
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 64, size / 64)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(1, 1, 62, 62), 15, 15)
        for x, y, end, top, start_color, end_color in ribbons:
            flow = QPainterPath(QPointF(x, y))
            flow.cubicTo(x + 18, y - 5, end - 26, top, end - 7, top)
            flow.lineTo(end, top)
            flow.lineTo(end - 6, top + 8)
            flow.cubicTo(end - 24, top + 8, x + 20, y + 2, x, y)
            gradient = QLinearGradient(x, y, end, top)
            gradient.setColorAt(0, QColor(start_color))
            gradient.setColorAt(1, QColor(end_color))
            painter.fillPath(flow, gradient)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


@lru_cache(maxsize=4)
def _control_icon(name: str) -> QIcon:
    icon = QIcon()
    marks = {
        "minimize": [[(3.5, 8), (12.5, 8)]],
        "maximize": [[(3.5, 3.5), (12.5, 3.5), (12.5, 12.5), (3.5, 12.5), (3.5, 3.5)]],
        "restore": [[(5.5, 3.5), (5.5, 2.5), (13.5, 2.5), (13.5, 10.5), (12.5, 10.5)],
                    [(2.5, 5.5), (10.5, 5.5), (10.5, 13.5), (2.5, 13.5), (2.5, 5.5)]],
        "close": [[(4, 4), (12, 12)], [(12, 4), (4, 12)]],
    }
    for size in (16, 32, 48):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 16, size / 16)
        painter.setPen(QPen(QColor("#dbe8f5"), 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for line in marks[name]:
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in line]))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def set_tone(widget: QWidget, tone: str) -> None:
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class ElidedLabel(QLabel):
    """Single-line label that keeps the full text available for tooltips and accessibility."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event):
        painter = QStylePainter(self)
        option = QStyleOption()
        option.initFrom(self)
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option)
        area = self.contentsRect().adjusted(self.margin(), 0, -self.margin(), 0)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        text = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, area.width()))
        painter.drawText(area, self.alignment(), text)
        painter.end()


class WrappingToolbar(QWidget):
    """Keep both control groups intact and move the second to a new row when needed."""

    def __init__(self, leading: QWidget, trailing: QWidget):
        super().__init__()
        self._leading, self._trailing = leading, trailing
        self._wrapped = False
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(10, 6, 10, 6)
        self._grid.setSpacing(6)
        self._grid.setColumnStretch(0, 1)
        self._grid.addWidget(leading, 0, 0)
        self._grid.addWidget(trailing, 0, 1, Qt.AlignmentFlag.AlignRight)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:
        width = max(self._leading.minimumSizeHint().width(), self._trailing.minimumSizeHint().width())
        margins = self._grid.contentsMargins()
        return QSize(width + margins.left() + margins.right(), self._grid.minimumSize().height())

    def resizeEvent(self, event):
        margins = self._grid.contentsMargins()
        width = self.width() - margins.left() - margins.right()
        wrapped = width < self._leading.minimumSizeHint().width() + self._trailing.sizeHint().width() + self._grid.spacing()
        if self._wrapped != wrapped:
            self._wrapped = wrapped
            self._grid.removeWidget(self._trailing)
            if wrapped:
                self._grid.addWidget(self._trailing, 1, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
            else:
                self._grid.addWidget(self._trailing, 0, 1, Qt.AlignmentFlag.AlignRight)
            self.updateGeometry()
        super().resizeEvent(event)


class _TitleBar(QWidget):
    def __init__(self, window: QWidget, *, resizable: bool, menus: bool):
        super().__init__(window)
        self.owner = window
        self.resizable = resizable
        self._press: QPoint | None = None
        self._drag_pos = QPoint()
        self._try_native_move = False
        self.setObjectName("windowChrome")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(62 if menus else 45)
        self.setStyleSheet("""
            QWidget#windowChrome { background: #151a22; border-bottom: 1px solid #293442; }
            QLabel#chromeCaption { background: transparent; color: #c5d0dc; font-size: 12px; }
            QLabel#chromeLogo { background: transparent; }
            QMenuBar#chromeMenus { background: transparent; color: #9aaabb; padding: 0; }
            QMenuBar#chromeMenus::item { background: transparent; padding: 5px 6px; border-radius: 5px; }
            QMenuBar#chromeMenus::item:selected { background: #1e2733; color: #edf3f6; }
            QToolButton#chromeControl, QToolButton#chromeClose {
                color: #dbe8f5; background: transparent; border: 0; border-radius: 4px;
            }
            QToolButton#chromeControl:hover, QToolButton#chromeControl:focus { background: #253b52; }
            QToolButton#chromeClose:hover, QToolButton#chromeClose:focus { background: #a7374c; }
            QToolButton#chromeControl:pressed { background: #324d68; }
            QToolButton#chromeClose:pressed { background: #c54559; }
        """)

        self._row = QGridLayout(self)
        self._row.setContentsMargins(18, 4, 8, 4)
        self._row.setHorizontalSpacing(10)
        self._row.setVerticalSpacing(0)
        left = QWidget()
        self._left = QHBoxLayout(left)
        self._left.setContentsMargins(0, 0, 0, 0)
        self._left.setSpacing(7)
        self._row.addWidget(left, 0, 0)
        self._row.setColumnStretch(0, 1)
        logo = QLabel()
        logo.setObjectName("chromeLogo")
        logo.setFixedSize(36 if menus else 25, 36 if menus else 28)
        logo.setPixmap(application_icon().pixmap(36 if menus else 23))
        logo.setToolTip("光序 LUXFLOW")
        logo.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._left.addWidget(logo)

        self.menubar = QMenuBar() if menus else None
        if self.menubar is not None:
            self.menubar.setObjectName("chromeMenus")
            self.menubar.setNativeMenuBar(False)
            self.menubar.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            self._left.addWidget(self.menubar)

        self.caption = QLabel()
        self.caption.setObjectName("chromeCaption")
        self.caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._left.addWidget(self.caption, 1)
        window.windowTitleChanged.connect(self._set_title)
        self._set_title(window.windowTitle())

        right = QWidget()
        self._right = QHBoxLayout(right)
        self._right.setContentsMargins(0, 0, 0, 0)
        self._right.setSpacing(2)
        self._right.addStretch()
        self._row.addWidget(right, 0, 2)
        self.maximize_button = None
        if resizable:
            self._right.addWidget(self._button("minimize", "最小化", window.showMinimized))
            self.maximize_button = self._button("maximize", "最大化", self.toggle_maximized)
            self._right.addWidget(self.maximize_button)
        self._right.addWidget(self._button("close", "关闭", window.close))
        QShortcut(QKeySequence("Alt+Space"), window, activated=self._show_menu_at_title)

    def set_workspace_widgets(self, status: QWidget, switcher: QWidget, actions: QWidget) -> None:
        self.caption.hide()
        self._left.insertWidget(1, status, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._left.addStretch()
        self._row.setColumnStretch(0, 0)
        self._row.addWidget(switcher, 0, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._row.setColumnStretch(2, 1)
        self._right.insertWidget(1, actions)
        self._right.insertSpacing(2, 6)

    def _set_title(self, title: str) -> None:
        self.caption.setText(title)
        self.caption.setToolTip(title)

    def _button(self, icon: str, label: str, callback) -> QToolButton:
        button = QToolButton()
        button.setObjectName("chromeClose" if icon == "close" else "chromeControl")
        button.setFixedSize(30, 30)
        button.setIcon(_control_icon(icon))
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.clicked.connect(callback)
        return button

    def toggle_maximized(self) -> None:
        if self.owner.isMaximized():
            self.owner.showNormal()
        else:
            self.owner.showMaximized()

    def sync_state(self) -> None:
        if self.maximize_button is not None:
            maximized = self.owner.isMaximized()
            label = "还原窗口" if maximized else "最大化"
            self.maximize_button.setIcon(_control_icon("restore" if maximized else "maximize"))
            self.maximize_button.setAccessibleName(label)
            self.maximize_button.setToolTip(label)

    def _show_menu_at_title(self) -> None:
        self._show_menu(self.mapToGlobal(QPoint(9, self.height())))

    def _show_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        if self.resizable:
            menu.addAction("还原窗口", self.owner.showNormal).setEnabled(self.owner.isMaximized())
            menu.addAction("最小化", self.owner.showMinimized)
            menu.addAction("最大化", self.owner.showMaximized).setEnabled(not self.owner.isMaximized())
            menu.addSeparator()
        menu.addAction("关闭", self.owner.close)
        menu.exec(position)

    def contextMenuEvent(self, event) -> None:
        self._show_menu(event.globalPos())
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._drag_pos = self.owner.pos()
            self._try_native_move = True
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        point = event.globalPosition().toPoint()
        delta = point - self._press
        if self._try_native_move:
            if delta.manhattanLength() < QApplication.startDragDistance():
                return
            if self.owner.isMaximized():
                anchor = self.mapFromGlobal(self._press)
                ratio = anchor.x() / max(1, self.width())
                self.owner.showNormal()
                self.owner.move(point.x() - round(self.owner.width() * ratio), point.y() - anchor.y())
                self._press = point
                self._drag_pos = self.owner.pos()
                delta = QPoint()
            self._try_native_move = False
            handle = self.owner.windowHandle()
            if handle is not None and handle.startSystemMove():
                self._press = None
                return
        self.owner.move(self._drag_pos + delta)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._press = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self.resizable and event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.toggle_maximized()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class _ResizeGrip(QWidget):
    def __init__(self, window: QWidget, edges: Qt.Edges, cursor: Qt.CursorShape):
        super().__init__(window)
        self.owner = window
        self.edges = edges
        self._press: QPoint | None = None
        self._geometry = QRect()
        self.setCursor(cursor)
        self.setStyleSheet("background: transparent;")

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        handle = self.owner.windowHandle()
        # A frameless Windows HWND has no sizing border for the system size command.
        native_resize = handle is not None and QApplication.platformName() != "windows"
        if not native_resize or not handle.startSystemResize(self.edges):
            self._press = event.globalPosition().toPoint()
            self._geometry = self.owner.geometry()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        delta = event.globalPosition().toPoint() - self._press
        area = QRect(self._geometry)
        minimum = self.owner.minimumSize().expandedTo(self.owner.minimumSizeHint())
        maximum = self.owner.maximumSize()
        if self.edges & Qt.Edge.LeftEdge:
            area.setLeft(min(area.right() - minimum.width() + 1,
                             max(area.right() - maximum.width() + 1, area.left() + delta.x())))
        elif self.edges & Qt.Edge.RightEdge:
            area.setWidth(max(minimum.width(), min(maximum.width(), area.width() + delta.x())))
        if self.edges & Qt.Edge.TopEdge:
            area.setTop(min(area.bottom() - minimum.height() + 1,
                            max(area.bottom() - maximum.height() + 1, area.top() + delta.y())))
        elif self.edges & Qt.Edge.BottomEdge:
            area.setHeight(max(minimum.height(), min(maximum.height(), area.height() + delta.y())))
        self.owner.setGeometry(area)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._press = None
        super().mouseReleaseEvent(event)


class _WindowChrome(QObject):
    CORNER_RADIUS = 12

    def __init__(self, window: QWidget, *, resizable: bool, menus: bool):
        super().__init__(window)
        self.owner = window
        flags = window.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowCloseButtonHint
        if resizable:
            flags |= Qt.WindowType.WindowMinMaxButtonsHint | Qt.WindowType.WindowSystemMenuHint
        window.setWindowFlags(flags)
        window.setWindowIcon(application_icon())
        self.titlebar = _TitleBar(window, resizable=resizable, menus=menus)
        self.grips = []
        if resizable:
            top, right, bottom, left = Qt.Edge.TopEdge, Qt.Edge.RightEdge, Qt.Edge.BottomEdge, Qt.Edge.LeftEdge
            self.grips = [_ResizeGrip(window, edges, cursor) for edges, cursor in (
                (top, Qt.CursorShape.SizeVerCursor), (right, Qt.CursorShape.SizeHorCursor),
                (bottom, Qt.CursorShape.SizeVerCursor), (left, Qt.CursorShape.SizeHorCursor),
                (top | left, Qt.CursorShape.SizeFDiagCursor), (top | right, Qt.CursorShape.SizeBDiagCursor),
                (bottom | right, Qt.CursorShape.SizeFDiagCursor), (bottom | left, Qt.CursorShape.SizeBDiagCursor),
            )]
        window.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.WindowStateChange:
            self.titlebar.sync_state()
        if kind in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.WindowStateChange):
            restored = not (self.owner.isMaximized() or self.owner.isFullScreen())
            self._update_window_shape(restored)
            self._position_grips(restored)
        return super().eventFilter(watched, event)

    def _update_window_shape(self, rounded: bool) -> None:
        if rounded:
            outline = QPainterPath()
            outline.addRoundedRect(QRectF(self.owner.rect()), self.CORNER_RADIUS, self.CORNER_RADIUS)
            self.owner.setMask(QRegion(outline.toFillPolygon().toPolygon()))
        elif not self.owner.mask().isEmpty():
            self.owner.clearMask()

    def _position_grips(self, active: bool) -> None:
        width, height = self.owner.width(), self.owner.height()
        edge, corner = 5, 10
        areas = (
            (corner, 0, width - 2 * corner, edge), (width - edge, corner, edge, height - 2 * corner),
            (corner, height - edge, width - 2 * corner, edge), (0, corner, edge, height - 2 * corner),
            (0, 0, corner, corner), (width - corner, 0, corner, corner),
            (width - corner, height - corner, corner, corner), (0, height - corner, corner, corner),
        )
        for grip, area in zip(self.grips, areas):
            grip.setGeometry(*area)
            grip.setVisible(active)
            if active:
                grip.raise_()


class FramelessWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._chrome = _WindowChrome(self, resizable=True, menus=True)
        self.setMenuWidget(self._chrome.titlebar)
        self.statusBar().setSizeGripEnabled(False)

    def menuBar(self) -> QMenuBar:
        return self._chrome.titlebar.menubar

    def set_workspace_widgets(self, status: QWidget, switcher: QWidget, actions: QWidget) -> None:
        self._chrome.titlebar.set_workspace_widgets(status, switcher, actions)

    def set_client_widget(self, widget: QWidget) -> None:
        self.setCentralWidget(widget)


class FramelessDialog(QDialog):
    def __init__(self, parent=None, *, resizable: bool = True):
        super().__init__(parent)
        if parent is not None:
            self.setPalette(parent.palette())
        self._chrome = _WindowChrome(self, resizable=resizable, menus=False)
        self._shell = QVBoxLayout(self)
        self._shell.setContentsMargins(0, 0, 0, 0)
        self._shell.setSpacing(0)
        self._shell.addWidget(self._chrome.titlebar)

    def set_client_widget(self, widget: QWidget) -> None:
        if self._shell.count() == 2:
            previous = self._shell.itemAt(1).widget()
            if previous is widget:
                return
            self._shell.removeWidget(previous)
            previous.hide()
            previous.deleteLater()
        self._shell.addWidget(widget, 1)
