"""Read-only numeric meter renderer. The installed file supplies data, never code."""
import math
from PySide6 import QtCore, QtGui, QtWidgets


class Meter(QtWidgets.QWidget):
    def __init__(self, main, spec):
        super().__init__()
        self.main = main
        self.spec = spec
        self.value = None
        self.setMinimumHeight(52)

    def display(self, value):
        if value != self.value:
            self.value = value
            self.update()

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        accent, surface, edge, _ = self.main.active_skin
        lo, hi = self.spec["min"], self.spec["max"]
        fraction = 0 if self.value is None else min(1, max(0, (self.value-lo)/(hi-lo)))
        color = self.spec.get("color", accent)
        if self.spec["style"] == "bar":
            w = max(1, (self.width()-20)/24)
            h = min(44, self.height()*0.65)
            for i in range(24):
                p.fillRect(QtCore.QRectF(10+i*w, (self.height()-h)/2, max(1,w-2), h),
                           QtGui.QColor(color if i<round(fraction*24) else edge))
            return
        r = min(self.width()/2.4, self.height()/1.48)
        cx, cy = self.width()/2, self.height()/2+.28*r
        arc = QtCore.QRectF(cx-r, cy-r, 2*r, 2*r)
        for ink, span in ((edge, 1), (color, fraction)):
            if span:
                p.setPen(QtGui.QPen(QtGui.QColor(ink), max(3,r*.09),
                                    QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
                p.drawArc(arc, 200*16, -round(220*16*span))
        p.setPen(QtGui.QPen(QtGui.QColor(accent), 1.4))
        for i in range(11):
            angle = math.radians(200-22*i)
            d = QtCore.QPointF(math.cos(angle)*r, -math.sin(angle)*r)
            p.drawLine(arc.center()+d*.89, arc.center()+d*(.75 if i%5==0 else .81))
        if self.value is not None:
            angle = math.radians(200-220*fraction)
            p.setPen(QtGui.QPen(QtGui.QColor(color), 2.5))
            p.drawLine(arc.center(), arc.center()+QtCore.QPointF(math.cos(angle), -math.sin(angle))*(.7*r))
            p.setBrush(QtGui.QColor(color))
            p.drawEllipse(arc.center(), 3, 3)
