"""Read-only playback of timestamped INFINILOG recordings."""
import csv
import math
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from app.core.acquisition import MAX_CHANNELS
from app.ui.localization import tr
from app.core.plot_sampling import peak_samples


def read_recording(path, cancelled):
    """Index in bounded chunks. The temporary file closes with the last mapped view."""
    with open(path, encoding="utf-8-sig", newline="") as source, tempfile.TemporaryFile() as cache:
        reader = csv.reader(source, strict=True)
        header = next(reader, [])
        if not 2 <= len(header) <= MAX_CHANNELS + 1 or header[0].strip() != "time_s":
            raise ValueError(tr("需要 time_s 和 1 至 32 列通道", "Expected time_s and 1–32 channels"))
        rows = []
        count = 0
        previous = -math.inf
        for row in reader:
            if cancelled.is_set():
                return None
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError(tr("列数错误，行 ", "Wrong column count at row ") + str(reader.line_num))
            stamp = float(row[0])
            if not math.isfinite(stamp) or stamp < previous:
                raise ValueError(tr("时间戳无效或倒退，行 ", "Invalid or decreasing timestamp at row ") + str(reader.line_num))
            previous = stamp
            rows.append([stamp, *(float(v) if v.strip() else np.nan for v in row[1:])])
            count += 1
            if len(rows) == 4096:
                cache.write(np.asarray(rows, dtype="float64").tobytes())
                rows.clear()
        if not count:
            raise ValueError(tr("文件没有数据", "No samples"))
        if rows:
            cache.write(np.asarray(rows, dtype="float64").tobytes())
        cache.flush()
        return header[1:], np.memmap(cache, mode="r", dtype="float64", shape=(count, len(header)))


class ReplayDialog(QtWidgets.QDialog):
    def __init__(self, parent, path, palette):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr("CSV 回放", "CSV playback") + " · " + Path(path).name)
        self.resize(880, 500)
        layout = QtWidgets.QVBoxLayout(self)
        self.status = QtWidgets.QLabel(tr("正在索引文件…", "Indexing recording…"))
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.plot = pg.PlotWidget(background="#0e151f")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setLabel("bottom", "t", units="s")
        self.plot.setMouseEnabled(x=False, y=True)
        for name in ("left", "bottom"):
            self.plot.getAxis(name).setTextPen("#cfd8dc")
        self.curve = self.plot.plot()
        self.views = QtWidgets.QHBoxLayout()
        self.views.addWidget(self.plot, 2)
        layout.addLayout(self.views, 1)
        self.preview = None
        self.picker = QtWidgets.QComboBox()
        self.picker.addItem(tr("回放组件 · 无","Replay card · None"))
        for ws in getattr(parent, "workspaces", []):
            for card in ws["panels"]:
                if getattr(card,"kind",None) in ("value","imu","accel"):
                    self.picker.addItem(ws["name"] + " · " + card.title.text(), card.to_dict())
        self.picker.setEnabled(False)
        if self.picker.count() > 1:
            layout.addWidget(self.picker)
        self.picker.currentIndexChanged.connect(self._preview_card)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000000)
        layout.addWidget(self.slider)
        controls = QtWidgets.QHBoxLayout()
        layout.addLayout(controls)
        self.play = QtWidgets.QPushButton(tr("播放", "Play"))
        self.play.setCheckable(True)
        self.channel = QtWidgets.QComboBox()
        self.channel.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.channel.setMinimumContentsLength(8)
        self.speed = QtWidgets.QComboBox()
        for rate in (0.25, 0.5, 1, 2, 4, 8):
            self.speed.addItem(f"{rate}×", rate)
        self.speed.setCurrentIndex(2)
        self.position = QtWidgets.QDoubleSpinBox()
        self.position.setDecimals(6)
        self.position.setSuffix(" s")
        self.position.setKeyboardTracking(False)
        for widget in (self.play, self.channel, self.speed, self.position, self.slider):
            widget.setEnabled(False)
            if widget is not self.slider:
                controls.addWidget(widget)
        self.palette_colors = palette
        self.cancelled = threading.Event()
        self.finished.connect(lambda _: self.cancelled.set())
        self.result_data = None
        self.error = ""
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(50)
        self.loader = threading.Thread(target=self._load, args=(path,), daemon=True)
        self.loader.start()

    def _load(self, path):
        try:
            self.result_data = read_recording(path, self.cancelled)
        except Exception as exc:
            self.error = str(exc)

    def _poll(self):
        if self.loader.is_alive():
            return
        self.timer.stop()
        if self.result_data is None:
            self.status.setText(tr("无法回放 ", "Playback failed ") + self.error)
            return
        names, self.data = self.result_data
        self.channel.addItems(names)
        self.channel.setCurrentIndex(0)
        self.times = self.data[:, 0]
        self.start = float(self.times[0])
        self.end = float(self.times[-1])
        self.position.setRange(self.start, self.end)
        for widget in (self.play, self.channel, self.speed, self.position, self.slider):
            widget.setEnabled(True)
        self.timer.timeout.disconnect(self._poll)
        self.timer.timeout.connect(self._advance)
        self.play.toggled.connect(self._toggle)
        self.slider.sliderPressed.connect(lambda: self.play.setChecked(False))
        self.position.editingFinished.connect(lambda: self.play.setChecked(False))
        self.slider.valueChanged.connect(lambda n: self.seek(self.start + (self.end - self.start) * n / 1000000))
        self.position.valueChanged.connect(self.seek)
        self.channel.currentIndexChanged.connect(lambda: self.seek(self.current))
        self.seek(self.start)
        self.picker.setEnabled(True)

    def snapshot_range(self, start, stop, max_rows, channels):
        right = self.times.searchsorted(stop, side="right")
        left = max(right-max_rows, self.times.searchsorted(start))
        return self.times[left:right], self.data[left:right, np.asarray(channels)+1].T

    def _preview_card(self):
        from app.ui.components import Component
        if self.preview:
            self.preview.hide()
            self.preview.deleteLater()
            self.preview = None
        cfg = self.picker.currentData()
        if cfg:
            self.preview = Component(self.parent(), cfg, QtWidgets.QToolButton())
            if self.preview.view:
                self.preview.view.apply_skin(self.parent().active_skin)
            top = self.preview.layout().itemAt(0).layout()
            for i in range(top.count()):
                top.itemAt(i).widget().hide()
            self.views.addWidget(self.preview, 1)
            self.seek(self.current)

    def _toggle(self, running):
        self.play.setText(tr("暂停", "Pause") if running else tr("播放", "Play"))
        if running:
            if self.current >= self.end:
                self.seek(self.start)
            self.last_tick = time.monotonic()
            self.timer.start(40)
        else:
            self.timer.stop()

    def _advance(self):
        now = time.monotonic()
        self.seek(self.current + (now - self.last_tick) * self.speed.currentData())
        self.last_tick = now
        if self.current >= self.end:
            self.play.setChecked(False)

    def seek(self, stamp):
        self.current = min(self.end, max(self.start, stamp))
        duration = max(1e-9, self.end - self.start)
        with QtCore.QSignalBlocker(self.position), QtCore.QSignalBlocker(self.slider):
            if not self.position.lineEdit().isModified():
                self.position.setValue(self.current)
            self.slider.setValue(round(1000000 * (self.current - self.start) / duration))
        right = self.times.searchsorted(self.current, side="right")
        if self.preview and right:
            card = self.preview
            t = float(self.times[right-1])
            if card.stamp is not None and (t < card.stamp or t-card.stamp > .4):
                card.reset()
            card.refresh(t, self.data[right-1,1:], self, None)
            if card.future:
                QtCore.QTimer.singleShot(30, card, lambda: self._settle(card,t))
        left = max(right - 600000, self.times.searchsorted(self.current - 10))
        channel = self.channel.currentIndex()
        values = self.data[left:right, channel + 1]
        ts, data = peak_samples(self.times[left:right], values[None, :], 2400)
        self.curve.setData(ts.reshape(-1), data[0], pen=self.palette_colors[channel], connect="finite")
        self.plot.setXRange(self.current - 10, self.current, padding=0)
        self.status.setText(f"{right:,} / {len(self.times):,}    ·    {self.current:.6f} / {self.end:.6f} s")

    def _settle(self, card, stamp):
        if card is self.preview and card.stamp == stamp and card.future:
            if card.future.done():
                right = self.times.searchsorted(stamp, side="right")
                card.refresh(stamp, self.data[right-1,1:], self, None)
            else:
                QtCore.QTimer.singleShot(30, card, lambda: self._settle(card,stamp))
