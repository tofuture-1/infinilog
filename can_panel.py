"""CAN/CAN FD workbench for the native Windows adapter."""
from collections import Counter, deque
from itertools import islice
import csv
import os
import tempfile
from threading import Thread
import pyqtgraph as pg
import json
from pathlib import Path
import sys
import time

from PySide6 import QtCore, QtWidgets, QtGui
from localization import tr
from decimal_axis import DecimalAxis
from dm_can_native import WIRE_PREFIX, find_library


def frame_seconds(frame, nominal, data_rate, brs=True):
    """Unstuffed estimate including the interframe gap, excluding errors."""
    length = len(bytes.fromhex(frame["data"]))
    overhead = 67 if frame["extended"] else 47
    if frame["fd"] and brs:
        return overhead / nominal + (length * 8 + (17 if length <= 16 else 21)) / data_rate
    return (overhead + length * 8 + (21 if frame["fd"] else 0)) / nominal


CAPACITY = 100_000
FIELDS = {2: "remote", 3: "extended", 4: "bus", 5: "id", 6: "direction", 7: "length"}


def display_value(col, value):
    if col == 2:
        return tr("远程帧", "Remote") if value else tr("数据帧", "Data")
    if col == 3:
        return tr("扩展帧", "Extended") if value else tr("标准帧", "Standard")
    if col == 5:
        return f"0x{value:X}"
    if col == 6:
        return tr("发送", "TX") if value else tr("接收", "RX")
    return str(value)


def export_csv(path, labels, rows):
    temp = tempfile.NamedTemporaryFile(mode="w", dir=Path(path).parent, delete=False,
                                       encoding="utf-8-sig", newline="")
    try:
        with temp:
            writer = csv.writer(temp)
            writer.writerow(labels + ["DLC", "device_ts", "channel", "unix_s"])
            for row in rows:
                writer.writerow([row["seq"], row["time"],
                                 *(display_value(c, row[k]) for c, k in FIELDS.items()),
                                 row["data"], row["dlc"], row["device_ts"], row["channel"],
                                 row["received_at"]])
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class FrameModel(QtCore.QAbstractTableModel):
    def __init__(self,parent):
        super().__init__(parent)
        self.rows = ()
        self.filters = {}
        self.labels = [tr("序号","No."),tr("时间戳","Time"),tr("帧类型","Frame"),
                       tr("帧格式","Format"),tr("CAN类型","Bus"),"ID",tr("状态","Status"),
                       tr("数据长度","Bytes"),tr("数据内容","Payload")]

    def rowCount(self,parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self,parent=QtCore.QModelIndex()):
        return len(self.labels)

    def headerData(self,section,orientation,role):
        if role==QtCore.Qt.ItemDataRole.DisplayRole and orientation==QtCore.Qt.Orientation.Horizontal:
            if section in self.filters:
                return display_value(section, self.filters[section]) + " ▾"
            return self.labels[section] + (" ▿" if section in FIELDS else "")

    def data(self,index,role):
        if not index.isValid():
            return None
        if role==QtCore.Qt.ItemDataRole.TextAlignmentRole:
            return QtCore.Qt.AlignmentFlag.AlignCenter
        if role not in (QtCore.Qt.ItemDataRole.DisplayRole,QtCore.Qt.ItemDataRole.ToolTipRole):
            return None
        row=self.rows[index.row()]
        col = index.column()
        if col in FIELDS and col != 7:
            return display_value(col, row[FIELDS[col]])
        return row[{0:"seq", 1:"time", 7:"length", 8:"data"}[col]]


class CanPanel(QtWidgets.QWidget):
    exported = QtCore.Signal(str)

    def __init__(self, root, configured_library="", parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.root = root
        self.library = configured_library
        self.process = QtCore.QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self._read_error)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self.operation = ""
        self.pending = bytearray()
        self.errors = bytearray()
        self.dropped = 0
        self.reported_error = False
        self.stopping = False
        self.nominal, self.data_rate = 1000000, 5000000
        self.rate_override = None
        self.scan = QtWidgets.QPushButton(tr("刷新设备", "Refresh devices"))
        self.scan.clicked.connect(self.discover)
        self.devices = QtWidgets.QComboBox()
        self.settings = QtWidgets.QPushButton(tr("CAN 设置", "CAN settings"))
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.devices, 1)
        buttons.addWidget(self.scan)
        self.install = QtWidgets.QPushButton(tr("安装 CAN 支持", "Install CAN support"))
        self.install.clicked.connect(lambda: self._start_helper("install"))
        self.install.setVisible(not bool(self.library_path()))
        buttons.addWidget(self.install)
        buttons.addWidget(self.settings)
        self.toggle = QtWidgets.QPushButton(tr("开始分析", "Start capture"))
        self.toggle.clicked.connect(self._toggle)
        buttons.addWidget(self.toggle)
        clear = QtWidgets.QPushButton(tr("清空"))
        clear.clicked.connect(self._clear)
        buttons.addWidget(clear)
        layout.addLayout(buttons)
        self.status = QtWidgets.QLabel(tr("未连接"))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.stats = QtWidgets.QLabel()
        self.stats.setWordWrap(True)
        tools = QtWidgets.QHBoxLayout()
        tools.addWidget(self.stats, 1)
        self.reset_filter = QtWidgets.QPushButton(tr("清除筛选", "Reset filters"))
        self.reset_filter.clicked.connect(lambda: self.set_filter(None))
        tools.addWidget(self.reset_filter)
        self.export = QtWidgets.QPushButton(tr("导出 CSV", "Export CSV"))
        menu = QtWidgets.QMenu(self.export)
        menu.addAction(tr("当前筛选", "Filtered"), lambda: self.save_csv(True))
        menu.addAction(tr("全部缓存", "All buffered"), lambda: self.save_csv(False))
        self.export.setMenu(menu)
        self.exported.connect(self.export_done)
        tools.addWidget(self.export)
        layout.addLayout(tools)
        self.table = QtWidgets.QTableView()
        self.model = FrameModel(self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(True)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.filter_menu)
        header.setMinimumSectionSize(55)
        for i,width in enumerate((85,130,95,95,115,125,85,110,230)):
            self.table.setColumnWidth(i,width)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.pages = QtWidgets.QTabWidget()
        self.pages.addTab(self.table, tr("帧列表", "Frames"))
        self.plot = pg.PlotWidget(axisItems={k: DecimalAxis(k) for k in ("left", "bottom")})
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("left", tr("估算负载 (%)", "Estimated load (%)"))
        self.plot.setLabel("bottom", tr("相对时间 (s)", "Relative time (s)"))
        self.plot.setXRange(-60, 0, padding=0)
        self.plot.setMouseEnabled(x=False, y=False)
        self.curve = self.plot.plot()
        self.pages.addTab(self.plot, tr("总线负载 · 60 s", "Bus load · 60 s"))
        layout.addWidget(self.pages, 1)
        self.history = deque(maxlen=300)
        self.frames = deque(maxlen=CAPACITY)
        self.filtered = deque()
        self.criteria = ()
        self.opened = False
        self.snapshot = ({"connected":False,"total":0},(),())
        self.load = deque()
        self.dirty = False
        self.ids = Counter()
        self.total = 0
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(250)

    def apply_skin(self, skin):
        accent, surface, edge, background = skin
        ink = "#253752" if QtGui.QColor(background).lightness() > 150 else "#cfd8dc"
        self.table.setStyleSheet(
            f"QTableView {{background:{background};color:{ink};gridline-color:{edge};"
            f"selection-background-color:{accent};selection-color:#101820;}}"
            f"QHeaderView::section {{background:{surface};color:{ink};padding:4px;border:1px solid {edge};}}")
        self.plot.setBackground(background)
        self.curve.setPen(pg.mkPen(accent, width=2))
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.setTextPen(ink)
            axis.setPen(ink)
            axis.label.setDefaultTextColor(QtGui.QColor(ink))

    def filter_menu(self, col):
        if col not in FIELDS:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction(tr("全部", "All"), lambda: self.set_filter(col))
        values = {2: [False, True], 3: [False, True], 4: ["CAN", "CAN FD", "FD BRS"],
                  6: [False, True]}.get(col)
        if values is None:
            values = sorted({r[FIELDS[col]] for r in self.frames})
        if len(values) > 40:
            def choose():
                value, ok = QtWidgets.QInputDialog.getItem(
                    self, "ID", "ID", [display_value(col, v) for v in values], 0, False)
                if ok:
                    self.set_filter(col, int(value, 0))
            menu.addAction(tr("选择 ID…", "Choose ID…"), choose)
        else:
            for v in values:
                action = menu.addAction(display_value(col, v))
                action.setCheckable(True)
                action.setChecked(self.model.filters.get(col) == v)
                action.triggered.connect(lambda checked, value=v: self.set_filter(col, value))
        header = self.table.horizontalHeader()
        menu.exec(header.mapToGlobal(QtCore.QPoint(header.sectionViewportPosition(col), header.height())))
        menu.deleteLater()

    def matches(self, row):
        for key, value in self.criteria:
            if row[key] != value:
                return False
        return True

    def set_filter(self, col, value=None):
        filters = self.model.filters
        if col is None:
            filters.clear()
        elif value is None:
            filters.pop(col, None)
        else:
            filters[col] = value
        self.criteria = tuple((FIELDS[c], v) for c, v in filters.items())
        self.filtered.clear()
        if filters:
            self.filtered.extend(r for r in self.frames if self.matches(r))
        self.dirty = True
        self._refresh()
        self.table.scrollToBottom()

    def save_csv(self, filtered):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "CAN CSV", "CAN.csv", "CSV (*.csv)")
        if not path:
            return
        rows = tuple(self.filtered if filtered and self.criteria else self.frames)
        labels = list(self.model.labels)
        self.export.setEnabled(False)

        def write():
            try:
                export_csv(path, labels, rows)
                result = tr("已导出 {} 帧", "Exported {} frames").format(len(rows))
            except Exception as exc:
                result = str(exc)
            self.exported.emit(result)
        Thread(target=write, daemon=False).start()

    def export_done(self, message):
        self.export.setEnabled(True)
        self.status.setText(message)

    def library_path(self):
        return find_library(self.root) or (self.library if self.library and Path(self.library).is_file() else "")

    def _start_helper(self, operation, *args):
        if self.operation:
            return
        path = self.root if operation == "install" else self.library_path()
        if not path:
            self.status.setText(tr("点击「安装 CAN 支持」从达妙下载运行库",
                                   "Use Install CAN support to download the runtime from DM"))
            return
        self.operation = operation
        self.pending.clear()
        self.errors.clear()
        self.reported_error = self.stopping = False
        self.scan.setEnabled(False)
        self.install.setEnabled(False)
        self.devices.setEnabled(False)
        self.toggle.setEnabled(operation == "capture")
        if operation == "capture":
            self.toggle.setText(tr("停止分析", "Stop capture"))
        self.status.setText(tr("正在开启", "Opening"))
        entry = [] if getattr(sys, "frozen", False) else [str(Path(__file__).with_name("infinilog.py"))]
        self.process.start(sys.executable, [*entry, "--can-native-helper", operation, path, *map(str, args)])

    def discover(self):
        self._start_helper("list")

    def _toggle(self):
        if self.operation:
            self.stop()
        elif self.devices.currentData() is None:
            self.discover()
        else:
            self._clear()
            self.dropped = 0
            self._start_helper("capture", self.devices.currentData(), *(self.rate_override or ()))

    def _read(self):
        self.pending.extend(bytes(self.process.readAllStandardOutput()))
        lines = self.pending.split(b"\n")
        self.pending = bytearray(lines.pop())
        prefix = WIRE_PREFIX.encode()
        for line in lines:
            if line.startswith(prefix):
                self._handle_message(json.loads(line[len(prefix):]))

    def _read_error(self):
        self.errors.extend(bytes(self.process.readAllStandardError()))
        del self.errors[:-4096]

    def _handle_message(self, message):
        if "error" in message:
            self.reported_error = True
            self.status.setText(message["error"])
        elif "devices" in message:
            count = message["devices"]
            current = self.devices.currentData()
            self.devices.clear()
            for index in range(count):
                self.devices.addItem(f"DM CAN · {index + 1}", index)
            if current is not None and current < count:
                self.devices.setCurrentIndex(current)
            self.status.setText(tr("发现 {} 个设备", "Found {} devices").format(count))
        elif "opened" in message:
            self.opened = True
            nominal, data, _ = message["opened"]
            self.nominal = max(1, nominal)
            self.data_rate = max(1, data or nominal)
            self.status.setText(tr("已开启 · {} / {} bit/s", "Open · {} / {} bit/s").format(self.nominal, self.data_rate))
        elif "frames" in message:
            self.dropped = message["dropped"]
            for row in message["frames"]:
                self.add_frame(row)

    def stop(self):
        if self.operation:
            self.stopping = True
            self.process.write(b"stop\n")
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)

    def _finished(self, code, _status):
        self.opened = False
        operation, self.operation = self.operation, ""
        self.devices.setEnabled(True)
        self.scan.setEnabled(True)
        self.install.setEnabled(True)
        self.toggle.setEnabled(True)
        self.toggle.setText(tr("开始分析", "Start capture"))
        if operation == "install" and code == 0 and not self.stopping:
            self.install.hide()
            QtCore.QTimer.singleShot(0, self.discover)
            return
        if self.stopping or (operation == "capture" and code == 0):
            self.status.setText(tr("未连接"))
        elif code and not self.reported_error:
            details = self.errors.decode("utf-8", errors="replace").strip()
            self.status.setText(tr("CAN 运行库异常退出 ({})", "CAN runtime exited unexpectedly ({})").format(code)
                                + (f" · {details[-300:]}" if details else ""))

    def _process_error(self, error):
        if error == QtCore.QProcess.ProcessError.FailedToStart:
            self.reported_error = True
            self.status.setText(self.process.errorString())
            self._finished(1, None)

    def _clear(self):
        self.snapshot = ({"connected": self.opened, "total": 0}, (), ())
        self.frames.clear()
        self.filtered.clear()
        self.history.clear()
        self.curve.clear()
        self.load.clear()
        self.ids.clear()
        self.total = 0
        self.dirty = True

    def add_frame(self, row):
        self.total += 1
        wall = time.time() + (row["ts"]-time.monotonic())
        stamp = time.strftime("%H:%M:%S",time.localtime(wall)) + f".{int(wall*1000)%1000:03d}"
        bus = ("FD BRS" if row["brs"] else "CAN FD") if row["fd"] else "CAN"
        row = dict(row, seq=self.total, time=stamp, received_at=wall, bus=bus,
                   length=len(bytes.fromhex(row["data"])))
        self.frames.append(row)
        if self.criteria:
            if self.filtered and self.filtered[0]["seq"] < self.frames[0]["seq"]:
                self.filtered.popleft()
            if self.matches(row):
                self.filtered.append(row)
        self.ids[(row["id"], row["extended"])] += 1
        now = row["ts"]
        self.load.append((now, frame_seconds(row, self.nominal, self.data_rate, row["brs"])))
        self._trim_load(now)
        self.dirty = True

    def _trim_load(self, now):
        while self.load and now - self.load[0][0] >= 1:
            self.load.popleft()

    def _refresh(self):
        self._trim_load(time.monotonic())
        busy = sum(duration for _, duration in self.load)
        # Publish immutable snapshots to HTTP readers, even when the serial tab is active.
        status = dict(connected=self.opened,total=self.total,dropped=self.dropped,
                      device=self.devices.currentText(),fps=len(self.load),load=busy,
                      nominal_bps=self.nominal,data_bps=self.data_rate)
        now = time.monotonic()
        if self.opened and (not self.history or now - self.history[-1][0] >= 0.15):
            self.history.append((now, busy * 100))
        if self.plot.isVisible() and self.history:
            end = self.history[-1][0]
            points = [(t-end, v) for t, v in self.history if end-t <= 60]
            self.curve.setData([x for x, _ in points], [y for _, y in points])
            self.plot.setYRange(0, max(0.01, max(y for _, y in points)*1.12), padding=0)
        frames = tuple(self.frames) if self.snapshot[0]["total"] != self.total else self.snapshot[1]
        status["oldest_seq"] = frames[0]["seq"] if frames else None
        self.snapshot = (status, frames, tuple(self.ids.items()))
        if not self.isVisible():
            return
        self.stats.setText(tr("总帧 {} · ID {} · {} 帧/秒 · 估算负载 {:.3%}",
                              "Frames {} · IDs {} · {} fps · Estimated load {:.3%}").format(
                                  self.total, len(self.ids), len(self.load), busy)
                           + (f" · {tr('丢帧', 'Dropped')} {self.dropped}"
                              if self.dropped else ""))
        if not self.dirty:
            return
        self.dirty = False
        bar = self.table.verticalScrollBar()
        follow = bar.value() >= bar.maximum()-1
        first = self.table.rowAt(0)
        anchor = self.model.rows[first]["seq"] if first >= 0 and self.model.rows else None
        self.model.beginResetModel()
        self.model.rows = tuple(self.filtered) if self.criteria else self.snapshot[1]
        self.pages.setTabText(0, tr("帧列表", "Frames") + f"  {len(self.model.rows):,} / {len(self.frames):,}")
        self.model.endResetModel()
        if follow:
            self.table.scrollToBottom()
        elif anchor and self.model.rows:
            from bisect import bisect_left
            bar.setValue(bisect_left(self.model.rows, anchor, key=lambda r: r["seq"]))

    def read_can(self, path, query):
        status, frames, counts = self.snapshot
        result = dict(status,source="can",endpoint=path)
        if path == "/can/statistics":
            result["ids"] = [dict(id=key[0],extended=key[1],count=n) for key,n in counts]
        elif path == "/can/frames":
            limit = int(query.get("limit",["200"])[0])
            if not 1 <= limit <= 1000:
                raise ValueError("limit")
            after = int(query.get("after",["0"])[0])
            ident = int(query["id"][0], 0) if "id" in query else None
            forward = "after" in query
            source = frames if forward else reversed(frames)
            matches = (r for r in source if (not forward or r["seq"] > after)
                       and (ident is None or r["id"] == ident))
            batch = list(islice(matches, limit))
            result["frames"] = batch if forward else batch[::-1]
        return result
