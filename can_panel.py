"""CAN/CAN FD workbench for the native Windows adapter."""
from collections import Counter, deque
import json
from pathlib import Path
import sys
import time

from PySide6 import QtCore, QtWidgets
from localization import tr
from dm_can_native import WIRE_PREFIX, find_library


def frame_seconds(frame, nominal, data_rate, brs=True):
    """Unstuffed estimate including the interframe gap, excluding errors."""
    length = len(bytes.fromhex(frame["data"]))
    overhead = 67 if frame["extended"] else 47
    if frame["fd"] and brs:
        return overhead / nominal + (length * 8 + (17 if length <= 16 else 21)) / data_rate
    return (overhead + length * 8 + (21 if frame["fd"] else 0)) / nominal


class CanPanel(QtWidgets.QWidget):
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
        layout.addWidget(self.stats)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["t", "ID", "CAN", "RX/TX", "DLC", tr("数据", "Data")])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.frames = deque(maxlen=300)
        self.load = deque()
        self.dirty = False
        self.ids = Counter()
        self.total = 0
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(250)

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
            nominal, data, _ = message["opened"]
            self.nominal = max(1, nominal)
            self.data_rate = max(1, data or nominal)
            self.status.setText(tr("已开启 · {} / {} bit/s", "Open · {} / {} bit/s").format(nominal, data))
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
        self.frames.clear()
        self.load.clear()
        self.ids.clear()
        self.total = 0
        self.dirty = True

    def add_frame(self, row):
        self.frames.append(row)
        self.total += 1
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
        if not self.isVisible():
            return
        busy = sum(duration for _, duration in self.load)
        self.stats.setText(tr("总帧 {} · ID {} · {} 帧/秒 · 估算负载 {:.1%}",
                              "Frames {} · IDs {} · {} fps · Estimated load {:.1%}").format(
                                  self.total, len(self.ids), len(self.load), busy)
                           + (f" · {tr('丢帧', 'Dropped')} {self.dropped}"
                              if self.dropped else ""))
        if not self.dirty:
            return
        self.dirty = False
        self.table.setRowCount(len(self.frames))
        for index, row in enumerate(reversed(self.frames)):
            values = (str(row["device_ts"]), f'{row["id"]:0{8 if row["extended"] else 3}X}',
                      ("FD" if row["fd"] else "2.0") + (" RTR" if row["remote"] else ""),
                      "TX" if row["direction"] else "RX", str(row["dlc"]), row["data"])
            for i, value in enumerate(values):
                self.table.setItem(index, i, QtWidgets.QTableWidgetItem(value))
