"""Plain decimal labels shared by serial plots and load history."""
import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets


def decimal_text(value, precision=7):
    if not math.isfinite(value):
        return "—"
    return np.format_float_positional(float(value), precision=precision, fractional=False, trim="-") if value else "0"


class DecimalAxis(pg.AxisItem):
    def __init__(self, orientation):
        super().__init__(orientation=orientation)
        self.enableAutoSIPrefix(False)
        self.setStyle(autoExpandTextSpace=True, hideOverlappingLabels=True)

        if orientation == "left":
            self.setCacheMode(QtWidgets.QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def paint(self, painter, option, widget=None):
        # The ordinary scrolling time axis changes every frame. Avoid recording
        # and replaying a QPicture and measuring every minor tick on each pan.
        low, high = self.range
        span = high - low
        width = self.size().width()
        if (self.orientation != "bottom" or self.logMode or self._tickLevels is not None
                or self._tickSpacing or self.scale != 1 or not self.style["showValues"]
                or not math.isfinite(span) or span < 1e-14 or width < 40):
            return super().paint(painter, option, widget)
        if self.style["tickFont"]:
            painter.setFont(self.style["tickFont"])
        metrics = painter.fontMetrics()
        target = span / max(2, int(width / max(60, metrics.horizontalAdvance("000.00") + 15)))
        decade = 10. ** math.floor(math.log10(target))
        step = next(n * decade for n in (1,2,5,10,20) if n * decade >= target)
        if not math.isfinite(step) or abs(low / step) > 1e14:
            return super().paint(painter, option, widget)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        painter.setPen(self.pen())
        painter.drawLine(QtCore.QLineF(0, 0, width, 0))
        grid = self.grid is not False and self.linkedView() is not None
        top = self.mapRectFromItem(self.linkedView(), self.linkedView().boundingRect()).top() if grid else 0
        minor = 5 if width * step / span >= 80 else 2
        begin = math.ceil(low / step * minor)
        end = math.floor(high / step * minor)
        lines = ([], [])
        major = []
        for i in range(begin, end+1):
            value = (i / minor) * step
            x = (value-low) / span * width
            level = int(bool(i % minor))
            if not level:
                major.append((x, value))
            lines[level].append(QtCore.QLineF(x, top, x, -self.style["tickLength"] / (level+1)))
        for level, segments in enumerate(lines):
            pen = QtGui.QPen(self.tickPen())
            if grid:
                color = pen.color()
                color.setAlpha(int(self.grid) // (level+1))
                pen.setColor(color)
            painter.setPen(pen)
            painter.drawLines(segments)
        painter.setPen(self.textPen())
        baseline = self.style["tickTextOffset"][1] + max(0,self.style["tickLength"]) + metrics.ascent()
        previous = -4
        for (x, _), text in zip(major, self.tickStrings([v for x,v in major],1,step)):
            length = metrics.horizontalAdvance(text)
            start = x - length/2
            if start >= previous+4 and start+length <= width:
                painter.drawText(QtCore.QPointF(start,baseline),text)
                previous = start + length

    def tickSpacing(self, minVal, maxVal, size):
        levels = super().tickSpacing(minVal, maxVal, size)
        # Minor grid lines cost more than the curve in a narrow overview card.
        # Preserve explicit user spacing and the major numeric scale.
        if size < 320 and not self._tickSpacing and not self.logMode:
            return levels[:1]
        return levels

    def generateDrawSpecs(self, painter):
        specs = super().generateDrawSpecs(painter)
        if specs is None:
            return None
        axis, ticks, labels = specs
        # Keep major ticks first and leave the full grid intact in small cards.
        vertical = self.orientation in ("left", "right")
        occupied = []
        visible = []
        metrics = painter.fontMetrics()
        for rect, flags, text in labels:
            if vertical:
                center = rect.center().y()
                half = metrics.height() / 2 + 1
            else:
                center = rect.center().x()
                half = metrics.horizontalAdvance(text) / 2 + 3
            lo, hi = center-half, center+half
            if any(lo < end and hi > start for start, end in occupied):
                continue
            occupied.append((lo, hi))
            visible.append((rect, flags, text))
        return axis, ticks, visible

    def tickStrings(self, values, scale, spacing):
        if not spacing or not math.isfinite(spacing):
            return [decimal_text(value, 16) for value in values]
        # Round off accumulated floating point noise at the current zoom level.
        digits = max(0, math.ceil(-math.log10(abs(spacing))) + 1)
        labels = []
        for value in values:
            if not math.isfinite(value):
                labels.append("—")
                continue
            label = f"{value:.{digits}f}"
            if digits:
                label = label.rstrip("0").rstrip(".")
            labels.append("0" if label == "-0" else label)
        return labels


class ScopeAxis(DecimalAxis):
    """Ten fixed screen divisions. Only the numeric scale follows the view."""

    divisions = 10

    def setTickFont(self, font):
        super().setTickFont(font)
        if self.orientation == "left":
            self.setWidth(QtGui.QFontMetrics(font).horizontalAdvance("-00000.000") + 12)

    def divisions_for_view(self, length):
        lo, hi = self.range
        vertical = self.orientation == "left"
        view = self.linkedView()
        reverse = (not view.yInverted() if vertical else view.xInverted()) if view else vertical
        if reverse:
            lo, hi = hi, lo
        return [(length * i / self.divisions, lo + (hi - lo) * (i / self.divisions))
                for i in range(self.divisions + 1)]

    def paint(self, painter, option, widget=None):
        if self.logMode or self._tickLevels is not None or self._tickSpacing:
            return super().paint(painter, option, widget)
        vertical = self.orientation == "left"
        width, height = self.size().width(), self.size().height()
        length = height if vertical else width
        if length < 1:
            return
        ticks = self.divisions_for_view(length)
        painter.save()
        try:
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            view = self.linkedView()
            if self.grid and view is not None:
                rect = self.mapRectFromItem(view, view.boundingRect())
                pen = QtGui.QPen(self.textPen())
                color = pen.color()
                color.setAlpha(round(self.grid * .65))
                pen.setColor(color)
                pen.setCosmetic(True)
                pen.setWidthF(1)
                pen.setDashPattern([4, 3])
                painter.setPen(pen)
                painter.drawLines([QtCore.QLineF(width, at, rect.right(), at) if vertical
                                   else QtCore.QLineF(at, rect.top(), at, 0) for at, _ in ticks])
            painter.setPen(self.pen())
            painter.drawLine(QtCore.QLineF(width if vertical else 0, 0, width, height if vertical else 0))
            painter.drawLines([QtCore.QLineF(width - 4, at, width, at) if vertical
                               else QtCore.QLineF(at, 0, at, 5) for at, _ in ticks])
            if not self.style["showValues"]:
                return
            if self.style["tickFont"]:
                painter.setFont(self.style["tickFont"])
            painter.setPen(self.textPen())
            metrics = painter.fontMetrics()
            step = abs(self.range[1] - self.range[0]) / self.divisions
            digits = min(15, max(3, 1 - math.floor(math.log10(step)))) if step > 0 else 3
            stride = next((n for n in (1, 2, 5, 10) if length * n / self.divisions >=
                           (metrics.height() + 4 if vertical else metrics.horizontalAdvance("-000.000") + 10)), 10)
            for i in range(0, self.divisions + 1, stride):
                at, value = ticks[i]
                text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
                if text == "-0":
                    text = "0"
                if vertical:
                    x = 2
                    y = max(0., min(height - metrics.height(), at - metrics.height() / 2))
                    available = width - x - 7
                else:
                    cell = length * stride / self.divisions
                    available = cell * (.6 if i in (0, self.divisions) else .78) - 2
                    x = max(0., min(width - available, at - available / 2))
                    y = 6
                if available <= 0:
                    continue
                painter.save()
                painter.translate(x, y + metrics.ascent())
                extent = max(1, metrics.horizontalAdvance(text))
                scale = min(1., available / extent)
                if vertical:
                    painter.translate(available - extent * scale, 0)
                elif i:
                    painter.translate((available - extent * scale) * (1 if i == self.divisions else .5), 0)
                painter.scale(scale, 1)
                painter.drawText(QtCore.QPointF(0, 0), text)
                painter.restore()
        finally:
            painter.restore()
