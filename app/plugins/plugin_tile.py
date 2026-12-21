"""Skin-aware two-line rows for the plugin browser."""
from PySide6 import QtCore, QtGui, QtWidgets


def configure_tiles(main, items):
    items.setItemDelegate(PluginTile(main, items))
    items.setMouseTracking(True)
    items.setUniformItemSizes(True)
    items.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
    items.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    items.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    items.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)


class PluginTile(QtWidgets.QStyledItemDelegate):
    def __init__(self, main, parent):
        super().__init__(parent)
        self.main = main

    def sizeHint(self, opt, index):
        return QtCore.QSize(120, max(54, opt.fontMetrics.height()*2+18))

    def paint(self, p, opt, index):
        p.save()
        try:
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            accent, surface, edge, background = self.main.active_skin
            light = QtGui.QColor(surface).lightness() > 150
            fg, muted = ("#172b45","#4b6279") if light else ("#e3eaf5","#9cacc4")
            r = QtCore.QRectF(opt.rect).adjusted(1, 2, -1, -2)
            selected = bool(opt.state & QtWidgets.QStyle.StateFlag.State_Selected)
            hover = bool(opt.state & QtWidgets.QStyle.StateFlag.State_MouseOver)
            tint = QtGui.QColor(accent)
            tint.setAlpha(38 if selected else 16)
            p.setPen(QtGui.QColor(accent if selected else edge))
            p.setBrush(tint if selected or hover else QtGui.QColor(background))
            p.drawRoundedRect(r, 7, 7)
            p.save()
            p.translate(r.left()+23, r.center().y())
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(tint)
            p.drawRoundedRect(QtCore.QRectF(-14,-14,28,28),6,6)
            p.setPen(QtGui.QPen(QtGui.QColor(accent),1.6))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            key = index.data(256)
            if key == "plot":
                p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                    [(-10,1),(-5,1),(-2,-8),(2,8),(5,0),(10,0)]]))
            elif key == "accel":
                for x,y in ((0,-10),(-9,7),(10,4)):
                    p.drawLine(0,0,x,y)
                    p.drawEllipse(QtCore.QPoint(x,y),2,2)
            elif key == "button":
                p.drawRoundedRect(QtCore.QRectF(-10,-7,20,14),4,4)
                p.drawLine(-4,0,4,0)
            elif index.data(258) == "theme":
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                for i, ink in enumerate(index.data(259) or [accent,edge,surface]):
                    p.setBrush(QtGui.QColor(ink))
                    p.drawRoundedRect(QtCore.QRectF(-9+i*6,-8,6,16),1.2,1.2)
            elif key in (":motion", "imu"):
                p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                    [(0,-10),(9,-5),(9,5),(0,10),(-9,5),(-9,-5)]]))
                for x,y in [(-9,-5),(9,-5),(0,10)]:
                    p.drawLine(0,0,x,y)
            elif key in (":controls", "slider"):
                for x,y in [(-4,-5),(4,5)]:
                    p.drawLine(-9,y,x-3,y)
                    p.drawLine(x+3,y,9,y)
                    p.drawEllipse(QtCore.QPoint(x,y),3,3)
            elif key in (":readings", "value"):
                font = QtGui.QFont(opt.font)
                font.setPixelSize(14)
                font.setBold(True)
                p.setFont(font)
                p.drawText(QtCore.QRect(-13,-13,26,26),QtCore.Qt.AlignmentFlag.AlignCenter,"12")
            elif key in ("level-meter", "meter:level-meter"):
                for i in range(4):
                    p.fillRect(-9+i*5,4-i*4,3,5+i*4,QtGui.QColor(accent))
            elif index.data(258) == "analysis":
                p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                    [(-10,6),(-4,-2),(1,2),(9,-8)]]))
            elif index.data(258) == "component":
                p.drawArc(QtCore.QRectF(-9,-7,18,18),210*16,-240*16)
                p.drawLine(0,2,5,-4)
            else:
                p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                    [(-10,4),(-6,4),(-6,-5),(0,-5),(0,5),(6,5),(6,-4),(10,-4)]]))
            p.restore()
            for i, text in enumerate((index.data(), index.data(257))):
                font = QtGui.QFont(opt.font)
                font.setBold(i == 0)
                if i and font.pointSizeF()>0:
                    font.setPointSizeF(font.pointSizeF()*.9)
                p.setFont(font)
                p.setPen(QtGui.QColor(fg if i==0 else muted))
                h = opt.fontMetrics.height()+2
                box = QtCore.QRectF(r.left()+44, r.center().y()+(i-1)*h, r.width()-54,h)
                p.drawText(box, QtCore.Qt.AlignmentFlag.AlignVCenter,
                           p.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideRight, max(1,int(box.width()))))
        finally:
            p.restore()
