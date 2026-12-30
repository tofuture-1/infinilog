"""Workspace actions. Only explicit, individually confirmed operator requests can write."""
import math
import struct
import time

from PySide6 import QtCore, QtWidgets as W
from app.ui.localization import tr

# J4310-2EC V1.2, pp. 17–18. Omit reserved SN and keep the legacy HW_VER
# entry for old projects. No documented field uniquely identifies the model.
REGISTERS = {
    0: "UV_VALUE", 1: "KT_VALUE", 2: "OT_VALUE", 3: "OC_VALUE", 4: "ACC",
    5: "DEC", 6: "MAX_SPD", 7: "MST_ID", 8: "ESC_ID", 9: "TIMEOUT",
    10: "CTRL_MODE", 11: "DAMP", 12: "INERTIA", 13: "HW_VER", 14: "SW_VER",
    16: "NPP", 17: "RS", 18: "LS", 19: "FLUX", 20: "Gr", 21: "PMAX",
    22: "VMAX", 23: "TMAX", 24: "I_BW", 25: "KP_ASR", 26: "KI_ASR",
    27: "KP_APR", 28: "KI_APR", 29: "OV_VALUE", 30: "GREF", 31: "DETA",
    32: "V_BW", 33: "IQ_C1", 34: "VL_C1", 35: "CAN_BR", 36: "SUB_VER",
    37: "BOOT_VER", 55: "DIR", 56: "M_OFF", 59: "IMAX", 60: "VBUS",
    61: "TPCB", 62: "TMTR", 63: "IU_OFF", 64: "IV_OFF", 65: "IW_OFF",
    80: "P_M", 81: "XOUT",
}
UINT_REGISTERS = {7, 8, 9, 10, 13, 14, 16, 35, 36, 37}


def setup(page, side, center):
    if not page.dm:
        help_text = W.QLabel(tr(
            "转动检查 · 先确认型号与反馈 ID，静止时归零，再手动转动输出轴。观察相对输出角与转速方向，核对减速比和输出反向。归零只影响显示。",
            "Rotation check · Verify model and feedback ID. Zero at rest, turn the shaft manually and check relative angle, ratio and direction. Zero affects display only."))
        help_text.setWordWrap(True)
        page.turn_result = W.QLabel()
        page.turn_result.setMinimumHeight(20)
        page.turn_result.setWordWrap(True)
        start = W.QPushButton(tr("开始手动转动检查", "Start manual rotation check"))
        def begin():
            if not page.panel.opened or not page.points or time.monotonic()-page.points[-1][0] >= 1:
                page.turn_result.setText(tr("请先确认实时反馈", "Live feedback required"))
                return
            page.turn_start = page.points[-1][1][-1]
            page.peak = page.turn_delta = 0.
        start.clicked.connect(begin)
        side.addWidget(start)
        side.addWidget(page.turn_result)
        start.setToolTip(help_text.text())
        help_text.deleteLater()
        add_jog(page, side)
        return
    page.request = None
    table = page.registers = W.QTableWidget(len(REGISTERS), 3)
    table.setHorizontalHeaderLabels(["RID", tr("参数", "Register"), tr("回读值", "Readback")])
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
    table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
    table.setMinimumHeight(210)
    center.addWidget(table, 1)
    for i, (rid, name) in enumerate(REGISTERS.items()):
        table.setItem(i, 0, W.QTableWidgetItem(str(rid)))
        table.setItem(i, 1, W.QTableWidgetItem(name))
        for col in (0, 1):
            table.item(i, col).setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    table.selectRow(tuple(REGISTERS).index(7))
    table.scrollToTop()
    from app.plugins.motor_protocol import DM_DOCUMENTED_READ
    page.read_format = W.QComboBox()
    page.read_format.addItems([tr("读参 · 4 字节", "Read · 4 bytes"), tr("读参 · 8 字节补零", "Read · 8 bytes padded")])
    page.read_format.setCurrentIndex(0 if page.model.currentIndex() in DM_DOCUMENTED_READ else 1)
    page.read_format.setToolTip(tr("新手册列出 4 字节请求，旧 SDK 使用 8 字节。每次只发所选格式。",
                                   "4-byte manual or legacy padded 8-byte SDK request. No fallback send."))
    side.addWidget(page.read_format)
    read = W.QPushButton(tr("读取选中参数", "Read selected register"))
    read.clicked.connect(lambda: query(page))
    side.addWidget(read)
    apply_limits = W.QPushButton(tr("应用回读量程到显示", "Use readback ranges"))
    def use_limits():
        cells = [table.item(tuple(REGISTERS).index(rid), 2) for rid in (21, 22, 23)]
        if not all(cells) or not all(spin.isEnabled() for spin in page.limits):
            page.notice.setText(tr("选择可编辑量程的型号，再分别读取 PMAX、VMAX、TMAX。",
                                   "Choose an editable model and read PMAX, VMAX and TMAX."))
            return
        for spin, cell in zip(page.limits, cells):
            with QtCore.QSignalBlocker(spin):
                spin.setValue(float(cell.text()))
        page.main.cfg[page.key] = [page.model.currentIndex(), *[field.value() for field in page.fields[1:]]]
        page.main.cfg["dm_display_ranges"][str(page.model.currentIndex())] = [spin.value() for spin in page.limits]
        page.main._schedule_save()
        page.reset()
        page.notice.setText(tr("已更新显示量程，未写电机。", "Display ranges updated locally."))
    apply_limits.clicked.connect(use_limits)
    side.addWidget(apply_limits)
    for enabled, title in ((False, tr("MIT 失能", "MIT disable")), (True, tr("MIT 使能", "MIT enable"))):
        button = W.QPushButton(title)
        button.clicked.connect(lambda _, flag=enabled: power(page, flag))
        side.addWidget(button)
    page.notice = W.QLabel()
    page.notice.setWordWrap(True)
    page.notice.setSizePolicy(W.QSizePolicy.Policy.Preferred, W.QSizePolicy.Policy.Minimum)
    side.addWidget(page.notice)


def query(page):
    i = page.registers.currentRow()
    if i < 0 or page.request:
        return
    rid = tuple(REGISTERS)[i]
    header = struct.pack("<HBB", page.motor.value(), 0x33, rid)
    target = page.model.currentIndex(), page.motor.value(), page.address.value()
    def same_target():
        return target == (page.model.currentIndex(), page.motor.value(), page.address.value()) and page.isVisible()
    payload = header + bytes(4) if page.read_format.currentIndex() else header
    if page.panel.composer.confirm(0x7ff, payload, purpose=f"READ {REGISTERS[rid]}", guard=same_target):
        page.registers.takeItem(i, 2)
        page.notice.setText(tr("等待回读", "Awaiting response"))
        req = page.request = (header, time.monotonic(), i)
        def timeout():
            if page.request is req:
                page.request = None
                page.notice.setText(tr("未收到匹配回读，请核对 RX 和 ID。", "No matching response. Check RX and ID."))
        QtCore.QTimer.singleShot(1000, page, timeout)


def receive(page, row):
    header, start, i = page.request
    if (row["id"] != page.address.value() or row["direction"] or row["extended"] or row["remote"]
            or row["fd"] or row.get("anomaly") or not 0 <= row["ts"] - start <= 1):
        return
    data = bytes.fromhex(row["data"])
    if len(data) != 8 or data[:4] != header:
        return
    row["parameter_reply"] = True
    page.request = None
    value, = struct.unpack("<I" if header[3] in UINT_REGISTERS else "<f", data[4:])
    if not math.isfinite(value) or (header[3] in (21, 22, 23) and not .001 <= value <= 100000):
        page.notice.setText(tr("回读值无效", "Invalid readback"))
        return
    if header[3] == 10:
        page.mode_at = time.monotonic()
    page.registers.setItem(i, 2, W.QTableWidgetItem(str(value) if isinstance(value, int) else f"{value:.7g}"))
    page.registers.item(i, 2).setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    page.notice.setText(f"{REGISTERS[header[3]]} = {value}")


def power(page, enabled):
    motor = page.motor.value()
    if not motor:
        page.notice.setText(tr("请设置非零 ID。", "Set a nonzero ID."))
        return
    if enabled:
        mode = page.registers.item(tuple(REGISTERS).index(10), 2)
        if not mode or mode.text() != "1" or time.monotonic()-getattr(page, "mode_at", 0) > 15:
            page.notice.setText(tr("请在 15 秒内读回 CTRL_MODE，限 MIT 模式。", "Read CTRL_MODE within 15 seconds. MIT only."))
            return
    label = tr("MIT 使能", "MIT enable") if enabled else tr("MIT 失能", "MIT disable")
    def unchanged():
        return (page.motor.value() == motor and page.isVisible()
                and (not enabled or (page.registers.item(tuple(REGISTERS).index(10), 2) is mode
                     and time.monotonic() - page.mode_at <= 15)))
    if page.panel.composer.confirm(motor, bytes([255]*7+[252 if enabled else 253]), purpose=label, guard=unchanged):
        page.notice.setText(tr("请核对反馈状态码，发送记录见底栏。", "Check feedback state and transmission log."))

def add_jog(page, side):
    from app.plugins.motor_protocol import dji_group

    mode = W.QComboBox()
    mode.addItems([tr("电压指令", "Voltage command"), tr("电流指令", "Current command")])
    value = W.QSpinBox()
    value.setRange(-100, 100)
    value.setPrefix(tr("试转原始值 ", "Test raw "))
    armed = W.QCheckBox(tr("仅连接单台空载电机，无其他发送端", "Isolated single motor"))
    test = W.QPushButton(tr("单次点动", "Single pulse"))
    warning = W.QLabel(tr("组帧会写入全部槽位。仅限独立空载台架。数值为原始量，不是转速。请先核对电调当前模式。",
                          "Writes all group slots. Isolated unloaded bench only. Raw units, not rpm. Verify the drive mode first."))
    warning.setWordWrap(True)
    warning.setSizePolicy(W.QSizePolicy.Policy.Preferred, W.QSizePolicy.Policy.Minimum)
    for widget in (mode, value, armed, test, warning):
        side.addWidget(widget)

    def reset(*_):
        mode.setVisible(page.model.currentIndex() == 2)
        armed.setChecked(False)
        value.setValue(0)

    page.model.currentIndexChanged.connect(reset)
    page.motor.valueChanged.connect(reset)
    mode.currentIndexChanged.connect(reset)
    page.reset_jog = reset
    reset()

    def jog():
        model, motor = page.model.currentIndex(), page.motor.value()
        command = value.value()
        if not armed.isChecked() or not command:
            page.turn_result.setText(tr("请确认隔离条件并设置非零原始值。", "Confirm isolation and enter a nonzero value."))
            return
        reset()
        ident, data = dji_group(model, motor, command, bool(mode.currentIndex()))
        def ready():
            if not page.isVisible() or model != page.model.currentIndex() or motor != page.motor.value():
                return False
            now = time.monotonic()
            rows = page.panel.session.latest_by_id
            valid = [r for (key, ext), (r, _) in rows.items()
                     if not ext and not r["direction"] and now-r["ts"] < .5]
            return (page.panel.opened and len(valid) == 1 and valid[0]["id"] == page.address.value()
                    and not valid[0]["fd"] and not valid[0]["remote"] and valid[0]["length"] == 8
                    and 0 <= now-valid[0]["ts"] < .15 and page.points
                    and now-page.points[-1][0] < .2 and abs(page.points[-1][1][1]) <= 1)
        if not ready():
            page.turn_result.setText(tr("需要单台静止电机的实时反馈，且无其他发送源。", "Requires fresh stationary feedback on an isolated bus."))
            return
        title = f"{page.model.currentText()} ID {motor} · {command:+d} raw"
        if page.panel.composer.confirm(ident, data, purpose=title, pulse_guard=ready):
            page.turn_result.setText(tr("请核对底栏归零结果和实际反馈。", "Verify zero command status and feedback."))

    test.clicked.connect(jog)
