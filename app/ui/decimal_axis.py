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
