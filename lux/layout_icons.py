"""Vector symbols and group colors shared by the editor workspaces."""

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


GROUP_COLORS = ("#75ddeb", "#c0acff", "#aef6da", "#f1a2c8", "#f4cd8a", "#b9d489", "#8cabfa", "#7ad1c6")


_STROKES = {
    "select": (((5, 3), (5, 19), (9, 15), (12, 21), (15, 20), (12, 14), (18, 13), (5, 3)),),
    "point": (((12, 3), (12, 7)), ((12, 17), (12, 21)), ((3, 12), (7, 12)), ((17, 12), (21, 12))),
    "strip": (((3, 17), (9, 6), (14, 16), (21, 5)),),
    "irregular": (((4, 8), (13, 4), (20, 9), (17, 20), (6, 17), (4, 8)),),
    "finish": (((5, 12), (10, 17), (19, 7)),),
    "csv": (((4, 13), (4, 19), (20, 19), (20, 13)), ((12, 3), (12, 14)), ((8, 10), (12, 14), (16, 10))),
    "choose_group": (((7, 4), (4, 4), (4, 7)), ((17, 4), (20, 4), (20, 7)),
                     ((4, 17), (4, 20), (7, 20)), ((20, 17), (20, 20), (17, 20))),
    "select_all": (((8, 4), (4, 4), (4, 8)), ((16, 4), (20, 4), (20, 8)),
                   ((4, 16), (4, 20), (8, 20)), ((20, 16), (20, 20), (16, 20)),
                   ((8, 12), (11, 15), (16, 9))),
    "set_group": (((4, 5), (13, 5), (20, 12), (12, 20), (4, 12), (4, 5)),),
    "coordinates": (((4, 4), (4, 20), (20, 20)), ((8, 15), (16, 7)), ((12, 7), (16, 7), (16, 11))),
    "port": (((8, 3), (8, 7)), ((16, 3), (16, 7)), ((5, 7), (19, 7)),
             ((7, 7), (7, 13), (10, 16), (14, 16), (17, 13), (17, 7)), ((12, 16), (12, 21))),
    "reverse": (((4, 8), (20, 8)), ((16, 4), (20, 8), (16, 12)),
                ((20, 16), (4, 16)), ((8, 12), (4, 16), (8, 20))),
    "renumber": (((8, 6), (19, 6)), ((8, 12), (19, 12)), ((8, 18), (19, 18))),
    "diagnostics": (((16, 16), (20, 20)), ((9, 11), (11, 13), (14, 9))),
    "print": (((7, 8), (7, 4), (17, 4), (17, 8)), ((7, 15), (4, 15), (4, 8), (20, 8), (20, 15), (17, 15)),
              ((7, 13), (17, 13), (17, 20), (7, 20), (7, 13))),
    "numbers": (((10, 4), (7, 20)), ((17, 4), (14, 20)), ((5, 9), (20, 9)), ((4, 15), (19, 15))),
    "align": (((4, 12), (20, 12)), ((12, 4), (12, 20)), ((4, 4), (7, 4), (7, 7))),
    "fit": (((8, 4), (4, 4), (4, 8)), ((16, 4), (20, 4), (20, 8)),
            ((4, 16), (4, 20), (8, 20)), ((20, 16), (20, 20), (16, 20))),
    "delete": (((5, 7), (19, 7)), ((8, 7), (8, 4), (16, 4), (16, 7)),
               ((7, 7), (8, 20), (16, 20), (17, 7)), ((10, 11), (10, 16)), ((14, 11), (14, 16))),
    "workspace_layout": (((14, 17.5), (21, 17.5)), ((17.5, 14), (17.5, 21))),
    "workspace_effects": (((2, 12), (5, 12), (8, 4), (12, 20), (16, 8), (19, 12), (22, 12)),),
    "workspace_players": (((7, 10), (9, 10)), ((11, 10), (13, 10)), ((15, 10), (17, 10)), ((7, 14), (17, 14))),
    "first_frame": (((5, 6), (5, 18)), ((17, 6), (8, 12), (17, 18), (17, 6))),
    "previous_frame": (((16, 6), (7, 12), (16, 18), (16, 6)),),
    "next_frame": (((8, 6), (17, 12), (8, 18), (8, 6)),),
    "play": (((8, 4), (19, 12), (8, 20), (8, 4)),),
    "pause": (((8, 5), (8, 19)), ((16, 5), (16, 19))),
    "export": (((12, 3), (12, 15)), ((8, 11), (12, 15), (16, 11)),
               ((4, 16), (4, 20), (20, 20), (20, 16))),
    "save": (((5, 3), (17, 3), (21, 7), (21, 21), (3, 21), (3, 3), (5, 3)),
             ((7, 3), (7, 8), (16, 8), (16, 3)), ((7, 21), (7, 13), (17, 13), (17, 21))),
    "folder": (((3, 6), (10, 6), (12, 8), (21, 8), (21, 19), (3, 19), (3, 6)),),
    "plus": (((12, 5), (12, 19)), ((5, 12), (19, 12))),
    "film": (((4, 4), (20, 4), (20, 20), (4, 20), (4, 4)), ((8, 4), (8, 20)), ((16, 4), (16, 20)),
             ((4, 9), (8, 9)), ((4, 15), (8, 15)), ((16, 9), (20, 9)), ((16, 15), (20, 15))),
    "spark": (((10, 3), (12, 9), (18, 11), (12, 13), (10, 19), (8, 13), (2, 11), (8, 9), (10, 3)),
              ((17, 17), (23, 17)), ((20, 14), (20, 20))),
}

_DOTS = {
    "point": ((12, 12),),
    "align": ((12, 12),),
    "strip": ((3, 17), (9, 6), (14, 16), (21, 5)),
    "irregular": ((4, 8), (13, 4), (20, 9), (17, 20), (6, 17)),
    "block": ((7, 7), (17, 7), (7, 17), (17, 17)),
    "screen": tuple((x, y) for x in (6, 12, 18) for y in (6, 12, 18)),
    "choose_group": ((9, 9), (15, 9), (12, 15)),
    "set_group": ((8, 9),),
    "renumber": ((4, 6), (4, 12), (4, 18)),
    "print": ((17, 11),),
}


@lru_cache(maxsize=96)
def tool_icon(name: str, *, accent: bool = False, dark: bool = False) -> QIcon:
    icon = QIcon()
    for ratio in (1, 2, 3):
        pixmap = QPixmap(24 * ratio, 24 * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor("#122722" if dark else "#aef6da" if accent else "#9aaabb")
        painter.setPen(QPen(ink, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for line in _STROKES.get(name, ()):
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in line]))
        if name in {"block", "screen", "fit"}:
            span = 17 if name != "fit" else 8
            painter.drawRoundedRect(QRectF(12 - span / 2, 12 - span / 2, span, span), 1.8, 1.8)
        elif name == "diagnostics":
            painter.drawEllipse(QRectF(4, 4, 13, 13))
        elif name == "workspace_layout":
            for x, y in ((3, 3), (14, 3), (3, 14)):
                painter.drawRoundedRect(QRectF(x, y, 7, 7), 1, 1)
        elif name == "workspace_players":
            painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        dot_radius = 1.1 if name == "screen" else 1.45
        for x, y in _DOTS.get(name, ()):
            painter.drawEllipse(QPointF(x, y), dot_radius, dot_radius)
        painter.end()
        icon.addPixmap(pixmap)
    return icon
