from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

RATES = (30, 60, 90, 120)
DEFAULT = 90


def rate(value):
    if type(value) is not int or not 10 <= value <= max(RATES):
        return DEFAULT
    return min(RATES, key=lambda v: abs(value - v))


class RefreshChoice(W.QComboBox):
    def __init__(self, saved=DEFAULT):
        super().__init__()
        self.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
        for n in RATES:
            self.addItem(f"{n} fps", n)
        self.setCurrentIndex(self.findData(rate(saved)))

    def value(self):
        return self.currentData()

    def wheelEvent(self, event):
        event.ignore()


def chart_font(base):
    font = G.QFont(base)
    if font.pointSizeF() <= 0:
        font.setPointSizeF(max(10, font.pixelSize() * 0.75))
    font.setPointSizeF(max(10, font.pointSizeF()))
    font.setWeight(max(G.QFont.Weight.Normal, font.weight()))
    font.setStyleStrategy(G.QFont.StyleStrategy.PreferAntialias)
    font.setHintingPreference(G.QFont.HintingPreference.PreferVerticalHinting)
    if hasattr(G.QFont, "Tag"):
        font.setFeature(G.QFont.Tag("tnum"), 1)
    return font


class MarkClick(C.QObject):
    marked = C.Signal(C.QPointF)

    def __init__(self, viewport, modifier):
        super().__init__(viewport)
        self.modifier = modifier
        self.cancelled = False
        self.origin = None
        viewport.installEventFilter(self)

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (C.QEvent.Type.Hide, C.QEvent.Type.WindowDeactivate, C.QEvent.Type.UngrabMouse):
            self.origin = None
        if t == C.QEvent.Type.MouseButtonPress and ev.button() == C.Qt.MouseButton.LeftButton:
            self.origin = None
            if self.modifier() is not None and ev.modifiers() == self.modifier():
                self.cancelled = False
                self.origin = ev.position()
                return True
        if self.origin is not None:
            if t == C.QEvent.Type.KeyPress and ev.key() == C.Qt.Key_Escape:
                self.cancelled = True
                return True
            if t == C.QEvent.Type.MouseMove:
                if (ev.position() - self.origin).manhattanLength() >= W.QApplication.startDragDistance():
                    self.cancelled = True
                return True
            if t == C.QEvent.Type.MouseButtonRelease and ev.button() == C.Qt.MouseButton.LeftButton:
                origin, self.origin = self.origin, None
                if not self.cancelled and (ev.position() - origin).manhattanLength() < W.QApplication.startDragDistance() and ev.modifiers() == self.modifier():
                    self.marked.emit(ev.position())
                return True
        return False


class DisplayTimer(C.QTimer):
    # Spread fractional milliseconds across ticks instead of running 120 at 125 Hz.
    def __init__(self, parent):
        super().__init__(parent)
        self.setTimerType(C.Qt.TimerType.PreciseTimer)
        self.timeout.connect(self._advance)

    def set_rate(self, fps):
        self.fps = fps
        self.remainder = fps // 2
        self._advance()

    def _advance(self):
        interval, self.remainder = divmod(1000 + self.remainder, self.fps)
        if self.interval() != interval:
            self.setInterval(interval)
