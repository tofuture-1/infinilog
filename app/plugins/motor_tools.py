"""CAN instruments and offline frame previews. Manual actions live in motor_sidebar."""
from collections import deque
from itertools import islice
import time
import csv
import io
import struct
import math

from PySide6 import QtCore, QtWidgets as W
from app.ui.localization import tr

from app.plugins.motor_protocol import (
    DM_ACTIONS, DM_NAMES, DM_SUGGESTED, DM_DOCUMENTED_READ, DM_RANGES, FAULTS, REDUCTIONS, dji_output, feedback, output_delta,
)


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
        layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.section = W.QLabel()
        self.section.setStyleSheet("font-weight: 600; padding: 4px 0;")
        head = self.head = W.QGridLayout()
        layout.addLayout(head)
        self.model = W.QComboBox()
        self.model.addItems([tr("DM6248 · 旧版","DM6248 · legacy"), tr("自定义量程", "Custom ranges"),
                             tr("J4310 · 示例","J4310 · example"), tr("J6248P · 示例","J6248P · example"),
                             *DM_NAMES[4:]] if dm else
                            ["M3508 · C620", "M2006 · C610", "GM6020"])
        head.addWidget(self.model, 0, 0)
        self.motor = W.QSpinBox()
        self.motor.setRange(0 if dm else 1, 15 if dm else 8)
        self.motor.setValue(1)
        self.motor.setPrefix("ID  ")
        head.addWidget(self.motor, 0, 1)
        self.address = W.QSpinBox()
        self.address.setRange(0, 2047)
        self.address.setDisplayIntegerBase(16)
        self.address.setPrefix("RX  0x")
        self.address.setReadOnly(not dm)
        head.addWidget(self.address, 0, 2)
        self.state = W.QLabel()
        self.state.setWordWrap(True)
        head.addWidget(self.state, 0, 3)
        self.export = W.QPushButton(tr("导出趋势 CSV", "Export trend CSV"))
        self.export.clicked.connect(self.save_trend)
        self.controls = W.QScrollArea()
        self.controls.setWidgetResizable(True)
        self.controls.setFrameShape(W.QFrame.Shape.NoFrame)
        side = W.QWidget()
        self.controls.setWidget(side)
        actions = W.QVBoxLayout(side)
        actions.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.target = W.QLabel()
        self.target.setWordWrap(True)
        actions.addWidget(self.target)
        actions.addWidget(self.export)
        self.limits = []
        if dm:
            command = W.QPushButton(tr("指令预览","Frame preview"))
            command.clicked.connect(self.show_commands)
            actions.addWidget(command)
            form = self.ranges = W.QBoxLayout(W.QBoxLayout.Direction.LeftToRight)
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
        layout.addWidget(self.section)
        grid = W.QGridLayout()
        self.grid = grid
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
        self.hint = hint = W.QLabel(tr("选中读数后加入波形 · 量程须与电调一致 · 位置为单圈反馈，未展开。",
                           "Select a reading and use Add to plot. Match drive ranges. Position is not unwrapped.")
                        if dm else tr("选中读数后加入波形 · 转子侧反馈，未换算减速比。M2006 第 7 字节保留。",
                                      "Select a reading and use Add to plot. Rotor values before reduction. M2006 byte 7 reserved."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        options = actions
        attach = W.QPushButton(tr("加入波形","Add to plot"))
        from app.ui.scope_tools import add_motor
        attach.clicked.connect(lambda: add_motor(self))
        options.addWidget(attach)
        if dm:
            detect = W.QPushButton(tr("查找反馈 ID","Find feedback IDs"))
            def candidates():
                found = sorted({(row["id"],int(row["data"][:2],16)&15)
                                for row in islice(reversed(panel.session.frames),2000)
                                if not row.get("anomaly") and not row["extended"] and not row["fd"]
                                and not row["direction"] and not row["remote"] and row["length"]==8})
                if not found:
                    W.QMessageBox.information(self,"CAN",tr("暂无候选帧","No candidate frames"))
                    return
                names = [f"RX 0x{rx:X}  ·  ID {n}" for rx,n in found]
                choice,ok = W.QInputDialog.getItem(self,"CAN",tr("仅按帧格式推测，请核对设备","Candidates only. Verify device."),names,0,False)
                if ok:
                    rx,n = found[names.index(choice)]
                    self.address.setValue(rx)
                    self.motor.setValue(n)
            detect.clicked.connect(candidates)
            options.addWidget(detect)
        else:
            self.ratio = W.QDoubleSpinBox()
            self.ratio.setRange(.001,100000)
            self.ratio.setDecimals(8)
            self.ratio.setPrefix(tr("减速比 ","Ratio "))
            self.ratio.setValue(REDUCTIONS[self.model.currentIndex()])
            self.reverse = W.QCheckBox(tr("输出反向","Reverse output"))
            prefs = main.cfg.get("dji_output")
            if isinstance(prefs,list) and len(prefs)==2 and type(prefs[0]) in (int,float):
                self.ratio.setValue(prefs[0])
                self.reverse.setChecked(prefs[1] is True)
            self.ratio.valueChanged.connect(self.configure)
            self.reverse.toggled.connect(self.configure)
            zero = W.QPushButton(tr("角度归零","Zero angle"))
            zero.clicked.connect(self.zero_angle)
            for widget in (self.ratio,self.reverse,zero):
                options.addWidget(widget)
        from app.plugins.motor_sidebar import setup
        setup(self, actions, layout)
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

    def zero_angle(self):
        self.turn_start = None
        self.turn_result.clear()
        if self.points:
            origin = self.points[-1][1][-1]
            self.points = deque(((t,(*v[:-1],v[-1]-origin)) for t,v in self.points),maxlen=2000)
            self.readings[-1].setText("0.000")

    def configure(self):
        if self.dm:
            index = self.model.currentIndex()
            preset = DM_RANGES[index]
            saved_ranges = self.main.cfg.get("dm_display_ranges")
            if not isinstance(saved_ranges, dict):
                saved_ranges = self.main.cfg["dm_display_ranges"] = {}
            if self.sender() is self.model:
                values = saved_ranges.get(str(index))
                if not (isinstance(values, list) and len(values) == 3 and
                        all(type(v) in (int, float) and .001 <= v <= 100000 for v in values)):
                    values = DM_SUGGESTED.get(index, (12.5, 30, 10))
                for spin, value in zip(self.limits, values):
                    with QtCore.QSignalBlocker(spin):
                        spin.setValue(value)
                self.read_format.setCurrentIndex(0 if index in DM_DOCUMENTED_READ else 1)
            for i, spin in enumerate(self.limits):
                spin.setEnabled(preset is None)
                if preset:
                    with QtCore.QSignalBlocker(spin):
                        spin.setValue(preset[i])
            saved_ranges[str(index)] = [spin.value() for spin in self.limits]
            self.hint.setText((tr("手册有读参定义。", "Read format documented. ") if index in DM_DOCUMENTED_READ
                               else tr("请确认当前固件支持寄存器读取。", "Check firmware register support. ")) +
                              tr("量程为本地显示值，请核对 PMAX、VMAX、TMAX。", "Verify local scaling against PMAX, VMAX and TMAX."))
        else:
            gm = self.model.currentIndex() == 2
            self.motor.setMaximum(7 if gm else 8)
            self.address.setValue((0x204 if gm else 0x200)+self.motor.value())
            if self.sender() is self.model:
                with QtCore.QSignalBlocker(self.ratio):
                    self.ratio.setValue(REDUCTIONS[self.model.currentIndex()])
            ratio = f"{self.ratio.value():.8g}"
            self.main.cfg["dji_output"] = [self.ratio.value(), self.reverse.isChecked()]
            self.hint.setText(tr("减速比 {}:1 · 单圈角与转速为转子值。相对输出角从首帧累积，要求相邻反馈转动小于半圈，断流后重新计零。M2006 无温度。",
                                 "Ratio {}:1 · Relative output starts at zero. Requires <½ rotor turn per frame. Gaps reset zero. M2006 has no temperature.").format(ratio))
        self.target.setText(f"{self.model.currentText()}   ID {self.motor.value()}  ·  RX 0x{self.address.value():X}")
        if self.dm:
            for row in range(self.registers.rowCount()):
                self.registers.takeItem(row, 2)
            self.notice.clear()
            self.request = None
        self.main.cfg[self.key] = [self.model.currentIndex(), *[f.value() for f in self.fields[1:]]]
        if self.sender() is not None:
            self.main._schedule_save()
        self.reset()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "cards"):
            return
        narrow = self.viewport().width() < 570
        columns = 2 if narrow else 3 if self.dm else 4
        if getattr(self, "_cols", None) == columns:
            return
        self._cols = columns
        for i, field in enumerate((self.model, self.motor, self.address, self.state)):
            self.head.removeWidget(field)
            self.head.addWidget(field, *divmod(i, 2 if narrow else 4))
        if self.dm:
            self.ranges.setDirection(W.QBoxLayout.Direction.TopToBottom if narrow else W.QBoxLayout.Direction.LeftToRight)
        for i, card in enumerate(self.cards):
            self.grid.removeWidget(card)
            self.grid.addWidget(card, i // columns, i % columns)

    def apply_skin(self, bg, accent, ink):
        if self.dm:
            self.registers.setStyleSheet(self.panel.table.styleSheet())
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
        self.section.setText(tr("当前读数", "Selected reading") + "   ·   " + self.names[index])
        for i, btn in enumerate(self.cards):
            btn.setChecked(i == index)
            value = self.readings[i]
            value.setProperty("selected", i == index)
            value.style().unpolish(value)
            value.style().polish(value)

    def hideEvent(self, event):
        if hasattr(self, "reset_jog"):
            self.reset_jog()
        super().hideEvent(event)

    def reset(self):
        if hasattr(self, "reset_jog"):
            self.reset_jog()
        self.turn_start = None
        if hasattr(self, "turn_result"):
            self.turn_result.clear()
        self.cursor = 0
        self.points.clear()
        self.export.setEnabled(False)
        self.state.setText(tr("等待反馈","Waiting"))
        for reading in self.readings:
            reading.setText("—")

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
            if not self.dm:
                if self.points and row["ts"] < self.points[-1][0]:
                    continue
                if self.points and row["ts"] - self.points[-1][0] >= 1:
                    self.points.clear()
                ratio = self.ratio.value() * (-1 if self.reverse.isChecked() else 1)
                values = dji_output(values, self.model.currentIndex(), ratio, self.points[-1][1] if self.points else None)
            if not self.dm and self.turn_start is not None:
                if not self.points:
                    self.turn_start = None
                    self.turn_result.setText(tr("反馈中断，检查已取消", "Feedback gap, check cancelled"))
                else:
                    self.peak = max(self.peak, abs(values[5]))
                    self.turn_delta = values[-1] - self.turn_start
            self.points.append((row["ts"],values))
            changed = True
        if not self.points:
            return
        t, values = self.points[-1]
        live = self.panel.opened and time.monotonic()-t < 1
        self.state.setText(tr("●  实时","●  Live") if live else tr("○  历史 / 断流","○  Stale"))
        if self.dm:
            desc = tr(*FAULTS[values[-1]]) if values[-1] in FAULTS else tr("未知","Unknown")
            self.state.setText(f"{self.state.text()} · 0x{values[-1]:X} {desc}")
        if not self.dm and self.turn_start is not None:
            if not live:
                self.turn_start = None
                self.turn_result.setText(tr("反馈中断，检查已取消", "Feedback gap, check cancelled"))
            else:
                self.turn_result.setText(f"Δ {self.turn_delta:+.2f}°  ·  {self.peak:.1f} rpm")
        if changed:
            self.export.setEnabled(True)
            for reading, v in zip(self.readings,values):
                reading.setText("—" if v!=v else f"{v:.3f}" if isinstance(v,float) else str(v))
