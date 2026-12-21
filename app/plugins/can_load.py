"""Bundled read-only workbench contribution. Device I/O belongs to the adapter."""
from collections import deque
import pyqtgraph as pg
from PySide6 import QtGui
from app.ui.decimal_axis import DecimalAxis
from app.ui.localization import tr


class LoadChart(pg.PlotWidget):
    def __init__(self):
        super().__init__(axisItems={k: DecimalAxis(k) for k in ("left", "bottom")})
        self.setMenuEnabled(False)
        self.hideButtons()
        self.showGrid(x=True, y=True, alpha=0.25)
        self.setLabel("left", tr("估算负载 (%)", "Estimated load (%)"))
        self.setLabel("bottom", tr("相对时间 (s)", "Relative time (s)"))
        self.setXRange(-60, 0, padding=0)
        self.setMouseEnabled(x=False, y=False)
        self.line = self.plot()
        self.history = deque(maxlen=402)

    def apply_skin(self, background, accent, ink):
        self.setBackground(background)
        self.line.setPen(pg.mkPen(accent, width=2))
        for name in ("left", "bottom"):
            axis = self.getAxis(name)
            axis.setTextPen(ink)
            axis.setPen(ink)
            axis.label.setDefaultTextColor(QtGui.QColor(ink))

    def reset_samples(self):
        self.history.clear()
        self.line.clear()

    def sample(self, now, busy, opened):
        if opened and (not self.history or now - self.history[-1][0] >= .15):
            self.history.append((now, busy*100))
        if self.isVisible() and self.history:
            end = self.history[-1][0]
            points = [(t-end, v) for t, v in self.history if end-t <= 60]
            self.line.setData([x for x, _ in points], [y for _, y in points])
            self.setYRange(0, max(.01, max(y for _, y in points)*1.12), padding=0)
