"""Reusable controls for the acquisition workspace."""
from PySide6 import QtCore, QtGui, QtWidgets


class FocusWheelGuard(QtCore.QObject):
    def eventFilter(self, control, event):
        if event.type() == QtCore.QEvent.Type.Wheel and not control.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(control, event)

    def install(self, sidebar):
        self.setParent(sidebar)
        controls = sidebar.findChildren(QtWidgets.QAbstractSpinBox)
        controls += sidebar.findChildren(QtWidgets.QComboBox)
        for control in controls:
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
    range_edited = QtCore.Signal(float, float)
    lock_requested = QtCore.Signal()
    margin = 9
    grip = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(19)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.bounds = (0.0, 0.0)
        self.selection = self.bounds
        self.drag = None
        self.accent = QtGui.QColor("#779FDF")
        self.locked = False
        self.setEnabled(False)

    def sync(self, bounds, selection):
        if self.drag is not None or self.locked:
            return
        if self.bounds != bounds or self.selection != selection:
            self.bounds = bounds
            self.selection = selection
            self.setEnabled(bounds[1] > bounds[0])
            self.update()

    def _pixel(self, value):
        lo, hi = self.bounds
        ratio = (value - lo) / (hi - lo) if hi > lo else 0
        return self.margin + max(0, min(1, ratio)) * max(1, self.width() - 2 * self.margin)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        center = self.height() / 2
        left, right = map(self._pixel, self.selection)
        painter.setPen(QtGui.QPen(self.palette().color(QtGui.QPalette.ColorRole.Mid), 3))
        painter.drawLine(QtCore.QPointF(self.margin, center),
                         QtCore.QPointF(self.width() - self.margin, center))
        painter.setPen(QtGui.QPen(self.accent, 4))
        painter.drawLine(QtCore.QPointF(left, center), QtCore.QPointF(right, center))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self.accent)
        for x in (left, right):
            painter.drawRoundedRect(QtCore.QRectF(x - 3, center - 6, 6, 12), 2, 2)
        if self.locked:
            x = (left + right) / 2
            painter.setPen(QtGui.QPen(self.accent, 1.5))
            painter.setBrush(self.palette().color(QtGui.QPalette.ColorRole.Window))
            painter.drawRoundedRect(QtCore.QRectF(x - 6, center - 2, 12, 9), 2, 2)
            painter.drawArc(QtCore.QRectF(x - 4, center - 7, 8, 10), 0, 180 * 16)

    def mousePressEvent(self, event):
        if self.locked or event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        lo, hi = self.bounds
        start, end = (min(hi, max(lo, v)) for v in self.selection)
        left, right = self._pixel(start), self._pixel(end)
        distance = min(abs(x - left), abs(x - right))
        if distance <= self.grip:
            mode = ("start" if x <= left else "end") if left == right else (
                "start" if abs(x - left) < abs(x - right) else "end"
            )
        else:
            mode = "move"
        self.drag = (mode, x, start, end)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.drag = None
            self.lock_requested.emit()
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag is None:
            return
        mode, x, start, end = self.drag
        lo, hi = self.bounds
        delta = (event.position().x() - x) * (hi - lo) / max(1, self.width() - 2 * self.margin)
        self._adjust(mode, start, end, delta)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.drag = None

    def keyPressEvent(self, event):
        key = event.key()
        if key in (QtCore.Qt.Key.Key_Space, QtCore.Qt.Key.Key_Return):
            self.lock_requested.emit()
            return
        if self.locked:
            event.ignore()
            return
        if key not in (QtCore.Qt.Key.Key_Left, QtCore.Qt.Key.Key_Right):
            super().keyPressEvent(event)
            return
        lo, hi = self.bounds
        start, end = (min(hi, max(lo, v)) for v in self.selection)
        delta = (hi - lo) * (0.01 if key == QtCore.Qt.Key.Key_Right else -0.01)
        mode = "end" if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier else "move"
        self._adjust(mode, start, end, delta)

    def _adjust(self, mode, start, end, delta):
        lo, hi = self.bounds
        minimum = (hi - lo) / 10000
        if mode == "start":
            start = max(lo, min(end - minimum, start + delta))
        elif mode == "end":
            end = min(hi, max(start + minimum, end + delta))
        else:
            width = max(minimum, end - start)
            start = min(hi - width, max(lo, start + delta))
            end = start + width
        if end > start:
            self.selection = (start, end)
            self.update()
            self.range_edited.emit(start, end)
