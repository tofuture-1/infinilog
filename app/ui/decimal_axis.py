"""Plain decimal labels shared by serial plots and load history."""
import math

import numpy as np
import pyqtgraph as pg


def decimal_text(value, precision=7):
    if not math.isfinite(value):
        return "—"
    return np.format_float_positional(float(value), precision=precision, fractional=False, trim="-") if value else "0"


class DecimalAxis(pg.AxisItem):
    def __init__(self, orientation):
        super().__init__(orientation=orientation)
        self.enableAutoSIPrefix(False)
        self.setStyle(autoExpandTextSpace=True, hideOverlappingLabels=True)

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
