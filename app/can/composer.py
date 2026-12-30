"""Manual single-frame transmission, independent of the serial editor."""
import json
import time

from PySide6 import QtCore, QtWidgets as W
from app.ui.localization import tr


class FrameComposer(W.QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.pending = None
        self.serial = 0
        layout = W.QVBoxLayout(self)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.format = W.QComboBox()
        self.format.addItems([tr("标准帧", "Standard"), tr("扩展帧", "Extended")])
        self.ident = W.QLineEdit()
        self.ident.setPlaceholderText("ID · HEX")
        self.ident.setMaximumWidth(120)
        self.payload = W.QLineEdit()
        self.payload.setPlaceholderText(tr("经典 CAN · 0–8 字节，例如 01 02 FF", "Classic CAN · 0–8 bytes, e.g. 01 02 FF"))
        self.send = W.QPushButton(tr("单次发送", "Send once"))
        self.send.clicked.connect(self.submit)
        for widget in (self.format, self.ident, self.payload, self.send):
            row.addWidget(widget)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(100)
        self.log.setPlaceholderText(tr("发送记录 · 每次需手动确认，不自动重发。适配器受理不代表设备执行。",
                                      "History · Confirm each frame. No retries. SDK acceptance is not device feedback."))
        layout.addWidget(self.log)

    def submit(self):
        try:
            ident = int(self.ident.text(), 16)
            data = bytes.fromhex(self.payload.text())
            extended = bool(self.format.currentIndex())
            if not 0 <= ident <= (0x1fffffff if extended else 0x7ff) or len(data) > 8:
                raise ValueError
        except ValueError:
            self.log.appendPlainText(tr("请检查 ID、帧格式及十六进制数据长度。", "Check ID, format and hexadecimal bytes."))
            return
        self.confirm(ident, data, extended)

    def confirm(self, ident, data, extended=False, purpose="", pulse_guard=None, guard=None):
        panel = self.panel
        adapter = panel.adapter
        generation = panel.session.generation
        if not panel.opened or not adapter or self.pending or adapter.stopping:
            W.QMessageBox.information(self, "CAN", tr("请先连接 CAN，等待上一帧处理完成。", "Open CAN and wait for the previous request."))
            return False
        label = f"{'EXT' if extended else 'STD'}  0x{ident:X}  [{len(data)}]  {data.hex(' ').upper()}"
        msg = f"{purpose}\n{panel.devices.currentText()} · CH 0\n{label}\n" + tr(
            "报文可能使设备动作。确认总线、目标及机械安全后，仅发送一次？",
            "This can cause motion. Verify bus, target and mechanical safety. Send once?")
        if pulse_guard is not None:
            msg = f"{purpose}\n{label}\n" + tr(
                "会同时清零同组其他电机。仅限独立台架。发一次后约 30 ms 请求归零，断线不能保证停止。确认已备好独立断电措施？",
                "All other slots will be zeroed. Isolated bench only. A zero frame follows after about 30 ms. Link failure can prevent stopping. Independent cutoff ready?")
        if W.QMessageBox.question(self, "CAN", msg, W.QMessageBox.StandardButton.Yes |
                                 W.QMessageBox.StandardButton.No, W.QMessageBox.StandardButton.No) != W.QMessageBox.StandardButton.Yes:
            return False
        if (not panel.opened or panel.adapter is not adapter or adapter.stopping or self.pending
                or generation != panel.session.generation or adapter.operation != "capture"):
            return False
        if guard is not None and not guard():
            self.log.appendPlainText(tr("参数已过期或目标发生变化，已取消。", "Stale parameters or changed target. Cancelled."))
            return False
        if pulse_guard is not None and not pulse_guard():
            self.log.appendPlainText(tr("反馈或目标已变化，取消点动。", "Target or feedback changed. Pulse cancelled."))
            return False
        self.serial += 1
        packet = dict(tx=self.serial, id=ident, extended=extended, data=data.hex(), expiry=time.monotonic()+0.5)
        if pulse_guard is not None:
            packet["pulse"] = True
            packet["expiry"] = time.monotonic()+.15
        line = (json.dumps(packet)+"\n").encode()
        if adapter.process.write(line) != len(line):
            self.log.appendPlainText(tr("写入失败", "Write failed"))
            return False
        self.pulsing = pulse_guard is not None
        self.pending = self.serial
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')}  #{self.serial}  {label}")
        QtCore.QTimer.singleShot(1200, self, lambda n=self.serial: self.finish(n, None))
        return True

    def finish(self, n, ok, zero=None):
        if n is not None and n == self.pending:
            self.pending = None
            result = tr("结果未知，未重试", "Unknown, no retry") if ok is None else (
                tr("适配器已受理", "SDK accepted") if ok else tr("发送失败或已过期", "Rejected or expired"))
            if self.pulsing:
                result += tr(" · 归零帧已受理", " · Zero accepted") if zero else tr(" · 未确认归零！", " · Zero unconfirmed!")
                if not zero:
                    W.QMessageBox.critical(self, "CAN", tr("未确认归零，请立即使用独立停机措施。", "Zero unconfirmed. Use the independent cutoff now."))
            self.log.appendPlainText(f"#{n}  {result}")
