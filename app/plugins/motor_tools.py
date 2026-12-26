"""Read-only CAN instruments. Commands are prepared locally, never sent here."""
from collections import deque
from itertools import islice
import time
import csv
import io
import struct
import math

import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets as W
from app.ui.decimal_axis import DecimalAxis
from app.ui.localization import tr

REDUCTIONS = (3591/187, 36., 1.)
DM_ACTIONS = (0xFC, 0xFD, 0xFE, 0xFB)


def output_delta(previous, current, ratio):
    return ((current-previous+4096) % 8192-4096)*360/(8192*ratio)


def dm_packet(mode, action, ident, params, limits):
    """DM-J4310-2EC V1.2 frame preview. This module has no transmit handle."""
    address = ident + mode * 256
    if not 0 <= mode <= 3 or not 0 <= ident <= 0x7ff or address > 0x7ff:
        raise ValueError("CAN ID")
    if action:
        return address, b"\xff"*7 + bytes([DM_ACTIONS[action-1]])
    p, v, kp, kd, torque, current = params
    if not all(map(math.isfinite, params)):
        raise ValueError("non-finite")
    if mode == 0:
        word = 0
        for x, lo, hi, bits in ((p,-limits[0],limits[0],16),(v,-limits[1],limits[1],12),
                                (kp,0,500,12),(kd,0,5,12),(torque,-limits[2],limits[2],12)):
            if not lo <= x <= hi or hi <= lo:
                raise ValueError("MIT range")
            word = (word << bits) | int((x-lo)*((1<<bits)-1)/(hi-lo))
        payload = word.to_bytes(8,"big")
    elif mode == 1:
        if v < 0:
            raise ValueError("V ≥ 0")
        payload = struct.pack("<ff",p,v)
    elif mode == 2:
        payload = struct.pack("<f",v)
    else:
        if not 0 <= v <= 100 or not 0 <= current <= 1:
            raise ValueError("V 0–100, I 0–1")
        payload = struct.pack("<fHH",p,round(v*100),round(current*10000))
    return address,payload


class FramePreview(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("达妙 · 指令预览", "DM · Frame preview"))
        layout = W.QFormLayout(self)
        note = W.QLabel(tr("J4310-2EC V1.2 协议 · 仅生成报文，不发送。\n请核对电调模式、CAN ID 和量程。切换此处选项不会更改电机模式。",
                           "J4310-2EC V1.2 · Preview only. Check drive mode, ID and ranges."))
        note.setWordWrap(True)
        layout.addRow(note)
        self.mode, self.action = W.QComboBox(), W.QComboBox()
        self.mode.addItems(["MIT",tr("位置 + 限速","Position + speed limit"),tr("速度","Speed"),tr("力位混控","Position + current limit")])
        self.action.addItems(tr("控制帧,使能,失能,保存零点,清除错误","Control,Enable,Disable,Save zero,Clear errors").split(","))
        layout.addRow(tr("模式","Mode"),self.mode)
        layout.addRow(tr("指令","Command"),self.action)
        self.ident = W.QSpinBox()
        self.ident.setRange(0,2047)
        self.ident.setValue(parent.motor.value())
        layout.addRow("CAN ID", self.ident)
        self.limits = [s.value() for s in parent.limits]
        self.inputs = []
        for name in ["P · rad","V · rad/s","Kp","Kd","T · N·m","I · 0–1"]:
            spin = W.QDoubleSpinBox()
            spin.setDecimals(4)
            spin.setRange(-100000,100000)
            self.inputs.append(spin)
            layout.addRow(name,spin)
            spin.valueChanged.connect(self.preview)
        self.result = W.QLineEdit()
        self.result.setReadOnly(True)
        layout.addRow(self.result)
        self.copy = W.QPushButton(tr("复制报文","Copy frame"))
        self.copy.clicked.connect(lambda: W.QApplication.clipboard().setText(self.result.text()))
        layout.addRow(self.copy)
        self.mode.currentIndexChanged.connect(self.preview)
        self.action.currentIndexChanged.connect(self.preview)
        self.ident.valueChanged.connect(self.preview)
        self.setMinimumWidth(410)
        self.preview()

    def preview(self):
        mode, action = self.mode.currentIndex(), self.action.currentIndex()
        for i, spin in enumerate(self.inputs):
            self.layout().setRowVisible(spin, not action and i in ((0,1,2,3,4),(0,1),(1,),(0,1,5))[mode])
        try:
            addr,data = dm_packet(mode,action,self.ident.value(),[v.value() for v in self.inputs],self.limits)
            self.result.setText(f"0x{addr:03X}   {data.hex(' ').upper()}")
            self.copy.setEnabled(True)
        except ValueError as exc:
            self.result.setText(str(exc))
            self.copy.setEnabled(False)
        self.adjustSize()


def feedback(row, dm, motor, limits):
    if (row.get("anomaly") or row["extended"] or row["remote"] or row["fd"]
            or row["direction"]):
        return
    b = bytes.fromhex(row["data"])
    if len(b) != 8:
        return
    if not dm:
        angle = int.from_bytes(b[:2], "big")
        if angle >= 8192:
            return
        return (angle * 360 / 8192, int.from_bytes(b[2:4], "big", signed=True),
                int.from_bytes(b[4:6], "big", signed=True), b[6], angle)
    if b[0] & 15 != motor:
        return
    p = int.from_bytes(b[1:3], "big")
    v = b[3] * 16 + (b[4] >> 4)
    t = (b[4] & 15) * 256 + b[5]
    return ((2*p/65535-1)*limits[0], (2*v/4095-1)*limits[1],
            (2*t/4095-1)*limits[2], b[6], b[7], b[0] >> 4)


class MotorPage(W.QScrollArea):
    def __init__(self, main, panel, dm):
        super().__init__()
        self.main, self.panel, self.dm = main, panel, dm
        self.key = "dm_motor" if dm else "dji_motor"
        self.setWidgetResizable(True)
        self.setFrameShape(W.QFrame.Shape.NoFrame)
        body = W.QWidget()
        self.setWidget(body)
        layout = W.QVBoxLayout(body)
        layout.setSpacing(10)
        head = W.QHBoxLayout()
        layout.addLayout(head)
        self.model = W.QComboBox()
        self.model.addItems(["DM6248", tr("自定义量程", "Custom ranges")] if dm else
                            ["M3508 · C620", "M2006 · C610", "GM6020"])
        head.addWidget(self.model)
        self.motor = W.QSpinBox()
        self.motor.setRange(0 if dm else 1, 15 if dm else 8)
        self.motor.setValue(1)
        self.motor.setPrefix("ID  ")
        head.addWidget(self.motor)
        self.address = W.QSpinBox()
        self.address.setRange(0, 2047)
        self.address.setDisplayIntegerBase(16)
        self.address.setPrefix("RX  0x")
        self.address.setReadOnly(not dm)
        head.addWidget(self.address)
        self.state = W.QLabel()
        head.addWidget(self.state, 1)
        self.export = W.QPushButton(tr("趋势 CSV…", "Trend CSV…"))
        self.export.clicked.connect(self.save_trend)
        head.addWidget(self.export)
        self.limits = []
        if dm:
            command = W.QPushButton(tr("指令…","Frames…"))
            command.clicked.connect(self.show_commands)
            head.addWidget(command)
            form = W.QHBoxLayout()
            layout.addLayout(form)
            for title, value in zip(("P ±", "V ±", "T ±"), (12.566, 20, 120)):
                spin = W.QDoubleSpinBox()
                spin.setDecimals(3)
                spin.setRange(.001, 100000)
                spin.setValue(value)
                spin.setPrefix(title)
                self.limits.append(spin)
                form.addWidget(spin)
        self.fields = [self.model, self.motor, self.address, *self.limits]
        saved = main.cfg.get(self.key)
        if isinstance(saved, list) and len(saved) == len(self.fields):
            for field, value in zip(self.fields, saved):
                if type(value) in (int, float) and 0 <= value <= 100000:
                    if field is self.model:
                        field.setCurrentIndex(min(int(value), field.count()-1))
                    else:
                        field.setValue(value if isinstance(field, W.QDoubleSpinBox) else int(value))
        self.names = ([tr("位置","Position")+" · rad", tr("速度","Speed")+" · rad/s",
                       tr("力矩","Torque")+" · N·m", "MOS · °C", tr("转子","Rotor")+" · °C", tr("状态码","State")]
                      if dm else [tr("单圈角","Angle")+" · °", tr("转速","Speed")+" · rpm",
                                  tr("电流","Current")+" · raw", tr("温度","Temp")+" · °C", tr("编码器","Encoder"),
                                  tr("输出转速","Output")+" · rpm", tr("相对输出角","Relative output")+" · °"])
        grid = W.QGridLayout()
        layout.addLayout(grid)
        self.cards = []
        self.readings = []
        for i, name in enumerate(self.names):
            btn = W.QPushButton()
            btn.setCheckable(True)
            btn.setMinimumHeight(54)
            btn.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Fixed)
            labels = W.QVBoxLayout(btn)
            labels.setContentsMargins(6,4,6,4)
            labels.setSpacing(1)
            title = W.QLabel(name)
            reading = W.QLabel("—")
            for label in (title, reading):
                label.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                labels.addWidget(label)
            btn.setAccessibleName(name)
            self.readings.append(reading)
            btn.clicked.connect(lambda _, n=i: self.select(n))
            grid.addWidget(btn, i//3, i%3, 1, 3 if i == 6 else 1)
            self.cards.append(btn)
        self.graph = pg.PlotWidget(axisItems={k: DecimalAxis(k) for k in ("left","bottom")})
        self.graph.setMinimumSize(300, 165)
        self.graph.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Ignored)
        self.graph.showGrid(x=True, y=True, alpha=.2)
        self.graph.setLabel("bottom", tr("相对时间 (s)", "Relative time (s)"))
        self.line = self.graph.plot()
        layout.addWidget(self.graph, 1)
        self.hint = hint = W.QLabel(tr("点击读数切换曲线 · 量程须与电调一致 · 位置为单圈反馈，未展开。",
                           "Select a reading to plot. Match drive ranges. Position is not unwrapped.")
                        if dm else tr("点击读数切换曲线 · 转子侧反馈，未换算减速比。M2006 第 7 字节保留。",
                                      "Select a reading to plot. Rotor values before reduction. M2006 byte 7 reserved."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        if not dm:
            tools = W.QHBoxLayout()
            layout.addLayout(tools)
            self.templates = W.QComboBox()
            self.templates.addItems(["STATUS","PING","PID:SPEED,Kp,Ki,Kd","PID:POSITION,Kp,Ki,Kd",
                                     "SMC:SPEED,k1,k2,k3","SMC:POSITION,k1,k2,k3"])
            tools.addWidget(self.templates)
            copy = W.QPushButton(tr("编辑并复制…","Edit & copy…"))
            copy.clicked.connect(self.prepare)
            tools.addWidget(copy)
            names = W.QPushButton(tr("C 板八通道命名","C-board labels"))
            names.clicked.connect(self.rename)
            tools.addWidget(names)
        self.points = deque(maxlen=2000)
        self.select(1)
        for field in self.fields:
            signal = field.currentIndexChanged if field is self.model else field.valueChanged
            signal.connect(self.configure)
        self.configure()
        self.apply_skin(*panel.chart_skin)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(100)

    def show_commands(self):
        dialog = FramePreview(self)
        dialog.exec()
        dialog.deleteLater()

    def prepare(self):
        value, ok = W.QInputDialog.getText(self, "CBoard HAL PID",
            tr("仅复制到剪贴板，不发送。按固件要求替换参数。", "Clipboard only. Replace placeholders for your firmware."),
            text=self.templates.currentText())
        if ok and value.strip():
            W.QApplication.clipboard().setText(value.strip())

    def save_trend(self):
        rows = tuple(self.points)
        if not rows:
            return
        path, _ = W.QFileDialog.getSaveFileName(self, tr("保存当前趋势","Save displayed trend"),
            f"{self.key}-{self.motor.value()}-{time.strftime('%Y%m%d-%H%M%S')}.csv", "CSV (*.csv)")
        if not path:
            return
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(["time_s", *self.names])
        for t, values in rows:
            writer.writerow([round(t-rows[0][0], 9), *[v if v==v else "" for v in values]])
        data = buf.getvalue().encode("utf-8-sig")
        file = QtCore.QSaveFile(path)
        if (not file.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
                or file.write(data) != len(data) or not file.commit()):
            W.QMessageBox.warning(self,"CSV",file.errorString())

    def configure(self):
        if self.dm:
            for spin, default in zip(self.limits, (12.566,20,120)):
                spin.setEnabled(bool(self.model.currentIndex()))
                if not spin.isEnabled():
                    spin.setValue(default)
        else:
            gm = self.model.currentIndex() == 2
            self.motor.setMaximum(7 if gm else 8)
            self.address.setValue((0x204 if gm else 0x200)+self.motor.value())
            ratio = ("3591/187","36","1")[self.model.currentIndex()]
            self.hint.setText(tr("减速比 {}:1 · 单圈角与转速为转子值。相对输出角从首帧累积，要求相邻反馈转动小于半圈，断流后重新计零。M2006 无温度。",
                                 "Ratio {}:1 · Relative output starts at zero. Requires <½ rotor turn per frame. Gaps reset zero. M2006 has no temperature.").format(ratio))
        self.main.cfg[self.key] = [self.model.currentIndex(), *[f.value() for f in self.fields[1:]]]
        if self.sender() is not None:
            self.main._schedule_save()
        self.reset()

    def rename(self):
        if W.QMessageBox.question(self, "CBoard HAL PID", tr("替换前八个串口通道名？已开始的录制仍沿用原表头。",
                "Replace the first eight serial labels? Active recording retains its header.")) != W.QMessageBox.StandardButton.Yes:
            return
        for i, name in enumerate(tr("目标转速,实际转速,目标位置,实际位置,电流指令,温度,在线状态,控制输出",
                                   "Target RPM,RPM,Target angle,Angle,Current command,Temperature,Online,Control output").split(",")):
            self.main._on_rename(i, name)
        self.main._rebuild_channels(self.main.channel_count)

    def apply_skin(self, bg, accent, ink):
        self.graph.setBackground(bg)
        self.line.setPen(pg.mkPen(accent, width=1))
        for side in ("bottom", "left"):
            self.graph.getAxis(side).setTextPen(ink)
        for card, reading in zip(self.cards, self.readings):
            reading.setObjectName("metricValue")
            card.setStyleSheet(f"QPushButton{{min-height:54px;max-height:54px;border-radius:10px;padding:0;font-weight:600;}}"
                               f"QLabel{{background:transparent;color:{ink};font-size:9pt;}}"
                               f"QLabel#metricValue{{font-size:14pt;font-weight:600;}}"
                               f"QLabel#metricValue[selected=\"true\"]{{color:{accent};}}"
                               f"QPushButton:hover{{border:1px solid {accent};}}"
                               f"QPushButton:checked{{background:{bg};color:{accent};border:2px solid {accent};}}")

    def select(self, index):
        self.index = index
        for i, btn in enumerate(self.cards):
            btn.setChecked(i == index)
            value = self.readings[i]
            value.setProperty("selected", i == index)
            value.style().unpolish(value)
            value.style().polish(value)
        self.graph.setLabel("left", self.names[index])
        self.graph.enableAutoRange()
        self.draw()

    def reset(self):
        self.cursor = 0
        self.points.clear()
        self.export.setEnabled(False)
        self.line.clear()
        self.state.setText(tr("等待反馈","Waiting"))
        for reading in self.readings:
            reading.setText("—")

    def draw(self):
        if getattr(self, "points", None):
            end = self.points[-1][0]
            self.line.setData([t-end for t,v in self.points], [v[self.index] for t,v in self.points])

    def refresh(self):
        if not self.isVisible():
            return
        session = self.panel.session
        if session.total < self.cursor:
            self.reset()
        count = session.total-self.cursor
        self.cursor = session.total
        limits = [f.value() for f in self.limits]
        changed = False
        if count > 5000 and not self.dm:
            self.points.clear()
            self.line.clear()
            self.export.setEnabled(False)
            self.state.setText(tr("等待反馈","Waiting"))
            for reading in self.readings:
                reading.setText("—")
        for row in reversed(list(islice(reversed(session.frames), min(count, 5000)))):
            if row["id"] != self.address.value():
                continue
            values = feedback(row, self.dm, self.motor.value(), limits)
            if values is None:
                continue
            if not self.dm and self.model.currentIndex()==1:
                values = (*values[:3], float("nan"), values[4])
            if not self.dm:
                ratio = REDUCTIONS[self.model.currentIndex()]
                angle = 0.
                if self.points:
                    last, previous = self.points[-1]
                    if 0 <= row["ts"]-last < 1:
                        angle = previous[-1] + output_delta(previous[4], values[4], ratio)
                    else:
                        self.points.clear()
                values = (*values, values[1]/ratio, angle)
            self.points.append((row["ts"],values))
            changed = True
        if not self.points:
            return
        t, values = self.points[-1]
        live = self.panel.opened and time.monotonic()-t < 1
        self.state.setText(tr("●  实时","●  Live") if live else tr("○  历史 / 断流","○  Stale"))
        if changed:
            self.export.setEnabled(True)
            for reading, v in zip(self.readings,values):
                reading.setText("—" if v!=v else f"{v:.3f}" if isinstance(v,float) else str(v))
            self.draw()
