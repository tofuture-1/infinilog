"""Reusable controls for the acquisition workspace."""
from random import Random

from PySide6 import QtCore, QtGui, QtWidgets


class FocusWheelGuard(QtCore.QObject):
    def eventFilter(self, control, event):
        if event.type() == QtCore.QEvent.Type.Wheel and not (
                control.hasFocus() or (isinstance(control, QtWidgets.QAbstractSpinBox) and control.lineEdit().hasFocus())):
            event.ignore()
            return True
        return super().eventFilter(control, event)

    def install(self, sidebar):
        self.setParent(sidebar)
        controls = sidebar.findChildren(QtWidgets.QAbstractSpinBox)
        controls += sidebar.findChildren(QtWidgets.QComboBox)
        for control in controls:
            if isinstance(control, QtWidgets.QAbstractSpinBox):
                control.setReadOnly(False)
                control.setKeyboardTracking(False)
                control.lineEdit().setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            control.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            control.installEventFilter(self)
            if isinstance(control, QtWidgets.QComboBox) and control.lineEdit():
                control.lineEdit().installEventFilter(self)


class ChannelNameEdit(QtWidgets.QLineEdit):
    """Keep the beginning of the name visible when the field is narrow."""

    def paintEvent(self, event):
        if self.hasFocus():
            super().paintEvent(event)
            return
        painter = QtGui.QPainter(self)
        option = QtWidgets.QStyleOptionFrame()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QtWidgets.QStyle.SubElement.SE_LineEditContents, option, self)
        rect.adjust(2, 0, -2, 0)
        metrics = painter.fontMetrics()
        painter.setPen(option.palette.color(QtGui.QPalette.ColorRole.Text))
        painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(self.text(), QtCore.Qt.TextElideMode.ElideRight, rect.width()))


class TimeRangeSlider(QtWidgets.QWidget):
    """A fixed seconds-per-pixel navigator referenced to the newest sample."""
    range_edited = QtCore.Signal(float, float)
    margin = 9

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(24)
        self.setMinimumWidth(46)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.bounds = (0.0, 0.0)
        self.selection = self.bounds
        self.oldest = 0.0
        self.drag = False
        self.accent = QtGui.QColor("#779FDF")
        self.setEnabled(False)

    def sync(self, bounds, selection, oldest=None):
        if self.drag:
            return
        old = self.bounds, self.selection, self.oldest
        self.bounds, self.selection = bounds, selection
        self.oldest = bounds[0] if oldest is None else oldest
        self.setEnabled(bounds[1] > bounds[0])
        if old != (self.bounds, self.selection, self.oldest):
            self.update()

    def _pixel(self, value):
        lo, hi = self.bounds
        fraction = (value - lo) / (hi - lo) if hi > lo else 0
        return self.margin + max(0, min(1, fraction)) * max(1, self.width() - 2 * self.margin)

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        center = self.height() / 2
        left, right = map(self._pixel, self.selection)
        start, end = map(self._pixel, self.bounds)
        p.setPen(QtGui.QPen(QtGui.QColor("#2a3442"), 3, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
        p.drawLine(QtCore.QPointF(start, center), QtCore.QPointF(end, center))
        p.setPen(QtGui.QPen(QtGui.QColor("#46566a"), 3))
        p.drawLine(QtCore.QPointF(self._pixel(self.oldest), center), QtCore.QPointF(end, center))
        for fraction in (0.25, 0.5, 0.75):
            x = start + fraction * (end - start)
            p.drawLine(QtCore.QPointF(x, center - 4), QtCore.QPointF(x, center - 2))
        p.setPen(QtGui.QPen(self.accent, 3))
        p.drawLine(QtCore.QPointF(left, center), QtCore.QPointF(right, center))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(self.accent)
        p.drawRoundedRect(QtCore.QRectF(right - 4, center - 6, 8, 12), 3, 3)

    def _move(self, end):
        lo, hi = self.bounds
        width = self.selection[1] - self.selection[0]
        if width <= 0 or hi <= lo:
            return
        minimum_end = min(hi, max(lo, self.oldest) + width)
        end = min(hi, max(minimum_end, end))
        self.selection = (end - width, end)
        self.update()
        self.range_edited.emit(*self.selection)

    def _seek(self, event):
        lo, hi = self.bounds
        ratio = (event.position().x() - self.margin) / max(1, self.width() - 2 * self.margin)
        self._move(lo + ratio * (hi - lo))

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.drag = True
            self._seek(event)
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag:
            self._seek(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.drag = False

    def keyPressEvent(self, event):
        lo, hi = self.bounds
        key = event.key()
        if key == QtCore.Qt.Key.Key_Home:
            self._move(lo)
        elif key == QtCore.Qt.Key.Key_End:
            self._move(hi)
        elif key in (QtCore.Qt.Key.Key_Left, QtCore.Qt.Key.Key_Right):
            delta = (hi - lo) / 100
            self._move(self.selection[1] + (delta if key == QtCore.Qt.Key.Key_Right else -delta))
        else:
            super().keyPressEvent(event)


class ConnectionLamp(QtWidgets.QWidget):
    colors = {
        "off": (42, 56, 73),
        "opening": (104, 143, 192),
        "waiting": (83, 123, 177),
        "receiving": (119, 159, 223),
    }

    def __init__(self):
        super().__init__()
        self.setFixedSize(17, 17)
        self.state = "off"
        self.bright = False

    def show_state(self, state, bright, label):
        if (state, bright) != (self.state, self.bright):
            self.state, self.bright = state, bright
            self.update()
        if self.toolTip() != label:
            self.setToolTip(label)
            self.setAccessibleName(label)

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        color = QtGui.QColor(*self.colors[self.state])
        if self.state != "off" and not self.bright:
            color = color.darker(155)
        p.setPen(QtGui.QPen(QtGui.QColor("#536279"), 1))
        p.setBrush(QtGui.QColor("#151c27"))
        p.drawEllipse(QtCore.QRectF(1.5, 1.5, 14, 14))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QtCore.QRectF(4, 4, 9, 9))


class ActivityButton(QtWidgets.QToolButton):
    """Paint matching line icons at one logical size on every screen."""

    paths = {
        "extensions": (((2,5),(9,1),(16,5),(9,9),(2,5)),((2,9),(9,13),(16,9)),((2,13),(9,17),(16,13))),
        "components": (((1,1),(7,1),(7,7),(1,7),(1,1)),((11,1),(17,1),(17,7),(11,7),(11,1)),
                       ((1,11),(7,11),(7,17),(1,17),(1,11)),((14,11),(14,17)),((11,14),(17,14))),
        "connection": (((2, 5), (10, 5), (10, 12), (2, 12), (2, 5)), ((4, 2), (4, 5)),
                       ((8, 2), (8, 5)), ((6, 12), (6, 16), (14, 16))),
        "commands": (((1, 3), (16, 3), (16, 15), (1, 15), (1, 3)), ((4, 6), (7, 9), (4, 12)),
                     ((9, 12), (13, 12))),
        "channels": (((1, 3), (16, 3), (16, 15), (1, 15), (1, 3)), ((11, 3), (11, 15)),
                     ((3, 11), (5, 7), (7, 11), (9, 7))),
        "settings": (((3, 2), (3, 16)), ((9, 2), (9, 16)), ((15, 2), (15, 16)),
                     ((1, 6), (5, 6)), ((7, 12), (11, 12)), ((13, 7), (17, 7))),
        "help": (((5, 6), (6, 3), (10, 3), (12, 5), (12, 7), (9, 10), (9, 11)),
                 ((9, 14), (9, 15))),
        "markers": (((3, 3), (15, 3), (15, 16), (9, 12), (3, 16), (3, 3)),),
        "can": (((1, 10), (4, 10), (4, 5), (8, 5), (8, 13), (12, 13), (12, 8), (17, 8)),),
        "ai": (((2, 4), (16, 4), (16, 13), (10, 13), (7, 16), (7, 13), (2, 13), (2, 4)),
               ((5, 8), (6, 8)), ((9, 8), (10, 8)), ((13, 8), (14, 8))),
    }

    def __init__(self, icon_name, label):
        super().__init__()
        self.icon_name = icon_name
        self.setObjectName("activityButton")
        self.setFixedSize(38, 38)
        self.setToolTip(label)
        self.setAccessibleName(label)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        color = QtGui.QColor(self.property("iconInk") or "#b7c5da")
        if self.isChecked():
            color = QtGui.QColor(self.property("accent") or "#779FDF")
        if self.icon_name == "help":
            p.setPen(QtGui.QPen(color, 1.4))
            p.drawEllipse(QtCore.QRectF(self.rect()).center(), 8.7, 8.7)
        p.setPen(QtGui.QPen(color, 1.4, QtCore.Qt.PenStyle.SolidLine,
                            QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin))
        p.translate((self.width() - 18) / 2, (self.height() - 18) / 2)
        if self.icon_name == "settings":
            p.translate(9,9)
            p.drawEllipse(QtCore.QPointF(),3,3)
            path = QtGui.QPainterPath()
            for tooth in range(8):
                for offset, radius in ((-22.5,6.4),(-12,6.4),(-9,8.7),(9,8.7),(12,6.4)):
                    point = QtCore.QLineF.fromPolar(radius,tooth*45+offset).p2()
                    if path.elementCount():
                        path.lineTo(point)
                    else:
                        path.moveTo(point)
            path.closeSubpath()
            p.drawPath(path)
            p.end()
            return
        for path in self.paths[self.icon_name]:
            p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in path]))


class WorkbenchSurface(QtWidgets.QWidget):
    def paintEvent(self, event):
        # The dot pattern is independent of card geometry. Reuse one tile even
        # when the backing store requests a large dirty region during panning.
        colors = (self.property("surface") or "#141b25", self.property("dots") or "#29374a")
        if getattr(self, "_pattern_colors", None) != colors:
            self._pattern_colors = colors
            self._tile = QtGui.QPixmap(14, 14)
            self._tile.fill(QtGui.QColor(colors[0]))
            dot = QtGui.QPainter(self._tile)
            dot.setPen(QtGui.QColor(colors[1]))
            dot.drawPoint(6, 6)
            dot.end()
        p = QtGui.QPainter(self)
        rect = event.rect()
        p.drawTiledPixmap(rect, self._tile, rect.topLeft())


class FrostedCard(QtWidgets.QWidget):
    """A rounded Qt surface with a cached, softened in-app texture."""

    _texture = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frosted = False

    @classmethod
    def _frost_texture(cls):
        if FrostedCard._texture is None:
            # Keep the blur entirely off the live plot's rendering path.
            tile_size = 112
            # Draw the static soft spots directly. Constructing a graphics
            # scene and a blur effect inside a paint event blocks first paint.
            tile = QtGui.QPixmap(tile_size, tile_size)
            tile.fill(QtCore.Qt.GlobalColor.transparent)
            painter = QtGui.QPainter(tile)
            for y in range(6, tile_size, 14):
                for x in range(6, tile_size, 14):
                    halo = QtGui.QRadialGradient(x, y, 6)
                    halo.setColorAt(0, QtGui.QColor(124, 164, 228, 13))
                    halo.setColorAt(1, QtGui.QColor(124, 164, 228, 0))
                    painter.fillRect(x-6, y-6, 12, 12, QtGui.QBrush(halo))
            grain = Random(779)
            for _ in range(1800):
                painter.setPen(QtGui.QColor(214, 229, 252, grain.randrange(3, 13)))
                painter.drawPoint(grain.randrange(tile_size), grain.randrange(tile_size))
            painter.end()
            FrostedCard._texture = tile
        return FrostedCard._texture

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.frosted:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        outline = QtGui.QPainterPath()
        outline.addRoundedRect(QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1), 11, 11)
        painter.setClipPath(outline)
        painter.drawTiledPixmap(self.rect(), self._frost_texture())


def plot_action_icon(action):
    pixmap = QtGui.QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    pen = QtGui.QPen(QtGui.QColor("#b7c9e2"), 1.55)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    if action in ("add", "close"):
        segments = ((2, 8, 14, 8), (8, 2, 8, 14)) if action == "add" else ((3.5, 3.5, 12.5, 12.5), (3.5, 12.5, 12.5, 3.5))
        for x0, y0, x1, y1 in segments:
            painter.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(x1, y1))
        painter.end()
        return QtGui.QIcon(pixmap)
    for x, y, dx, dy in ((2, 2, 1, 1), (14, 2, -1, 1), (2, 14, 1, -1), (14, 14, -1, -1)):
        if action == "restore":
            x, y, dx, dy = x + dx * 4, y + dy * 4, -dx, -dy
        painter.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + dx * 4, y))
        painter.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x, y + dy * 4))
    if action == "fit":
        painter.drawLine(QtCore.QPointF(8, 4), QtCore.QPointF(8, 12))
        for y, dy in ((4, 1), (12, -1)):
            painter.drawLine(QtCore.QPointF(8, y), QtCore.QPointF(6, y + 2 * dy))
            painter.drawLine(QtCore.QPointF(8, y), QtCore.QPointF(10, y + 2 * dy))
    painter.end()
    return QtGui.QIcon(pixmap)
