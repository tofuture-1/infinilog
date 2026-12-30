"""Workspace cards with explicit session-scoped command enablement."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import math
import time
from threading import Event

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from app.ui.localization import tr
from app.ui.workspace_widgets import CardAction, CardHeader, FrostedCard, plot_action_icon
from app.ui.motion import SpatialView, angles, fuse, quaternion, rotation
from app.ui.serial_commands import encode_payload
from app.core.acquisition import SerialWorker

KINDS = {"value": ("数值", "Value"), "imu": ("IMU 姿态", "IMU attitude"),
         "accel": ("加速度向量", "Acceleration"), "button": ("按钮", "Button"),
         "slider": ("滑条", "Slider")}
CARD_MIME = "application/x-infinilog-component"
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="imu")


class Library(QtWidgets.QListWidget):
    def startDrag(self, actions):
        item = self.currentItem()
        if item:
            drag = QtGui.QDrag(self)
            mime = QtCore.QMimeData()
            mime.setData(CARD_MIME, item.data(256).encode())
            drag.setMimeData(mime)
            drag.exec(QtCore.Qt.DropAction.CopyAction)


def library(main):
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    layout.addWidget(QtWidgets.QLabel(tr("组件", "Components")))
    search = QtWidgets.QLineEdit()
    search.setPlaceholderText(tr("搜索组件", "Search components"))
    layout.addWidget(search)
    hint = QtWidgets.QLabel(tr("双击添加 · 拖到图卡边缘分屏", "Double-click to add or drag to an edge"))
    hint.setWordWrap(True)
    layout.addWidget(hint)
    items = Library()
    from app.plugins.plugin_tile import configure_tiles
    configure_tiles(main, items)
    items.setDragEnabled(True)
    notes = {
        "plot":tr("多通道曲线和柱形","Multi-channel lines and bars"),
        "value":tr("单通道实时读数","Single live reading"),
        "imu":tr("四元数、欧拉角或六轴融合","Quaternion, Euler or fusion"),
        "accel":tr("三轴向量与轨迹，可去重力","XYZ trail and gravity removal"),
        "button":tr("单击、按住或切换命令","Click, hold or toggle"),
        "slider":tr("松手发送或限频调节","Release or rate-limited send")}
    layout.addWidget(items)
    preferred = None

    def remember(item, previous):
        nonlocal preferred
        if item:
            preferred = item.data(256)

    items.currentItemChanged.connect(remember)

    def populate(*_):
        block = QtCore.QSignalBlocker(items)
        selected = 0
        items.clear()
        for kind in main.components.kinds():
            if kind.startswith("meter:"):
                from app.plugins.extension_panel import info
                name, note = info(main.extensions.installed[kind[6:]])
            else:
                name = tr(*KINDS[kind]) if kind != "plot" else tr("波形","Waveform")
                note = notes[kind]
            if search.text().casefold() not in (name + note).casefold():
                continue
            entry = QtWidgets.QListWidgetItem(name)
            entry.setData(256, kind)
            entry.setData(257, note)
            entry.setData(258, "component")
            if preferred == kind:
                selected = items.count()
            entry.setToolTip(note)
            items.addItem(entry)
        items.setCurrentRow(selected)
        block.unblock()
    main.refresh_library = populate
    items.itemDoubleClicked.connect(lambda item: main._add_component(item.data(256)))
    search.textChanged.connect(populate)
    populate()
    return page


class Binding(QtWidgets.QComboBox):
    def __init__(self, main, index):
        super().__init__()
        self.setAcceptDrops(True)
        self.addItem(tr("未绑定", "Unbound"), -1)
        for i, name in enumerate(main.channel_names):
            self.addItem(f"{i+1} · {name}", i)
        self.setCurrentIndex(index+1)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat("application/x-infinilog-channel"):
            event.acceptProposedAction()

    def dropEvent(self, event):
        try:
            index = int(bytes(event.mimeData().data("application/x-infinilog-channel")))
        except ValueError:
            return
        if 0 <= index < 32:
            self.setCurrentIndex(index+1)
            event.acceptProposedAction()


def payload(options, value, release=False):
    text = options.get("release" if release else "text", "")
    if not text:
        raise ValueError(tr("请先设置命令", "Configure a command first"))
    formatted = f"{value:.{options.get('precision', 2)}f}"
    text = text.replace("{value}", formatted)
    data = encode_payload(text, options.get("hex", False), options.get("ending", ""), True)
    if not data or len(data) > 4096:
        raise ValueError("Invalid command length")
    return data


class Component(FrostedCard):
    receipt = QtCore.Signal(str, int)

    def __init__(self, main, cfg, grip):
        super().__init__()
        self.main = main
        self.cfg = deepcopy(cfg)
        self.kind = cfg["type"]
        self.available = main.components.available(self.kind)
        self.meter = None
        title = tr(*KINDS.get(self.kind, ("未知组件", "Unknown")))
        if self.kind.startswith("meter:"):
            from app.plugins.extension_panel import info
            item = main.extensions.installed.get(self.kind[6:])
            title = info(item)[0] if item else self.kind[6:]
        self.options = self.cfg.setdefault("options", {}) if self.available else {}
        self.bindings = self.cfg.setdefault("bindings", []) if self.available else []
        self.grip = grip
        self.setObjectName("panelCard")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
        self.setMinimumSize(220, 160)
        self.setAcceptDrops(True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 5)
        layout.setSpacing(3)
        self.header = header = CardHeader()
        top = header.layout()
        layout.addWidget(header)
        self.title = QtWidgets.QLineEdit(str(cfg.get("title") or title))
        self.title.setObjectName("panelTitle")
        self.title.setMinimumWidth(36)
        self.title.setMaximumWidth(115)
        self.title.setMaxLength(64)
        self.title.textChanged.connect(main._schedule_save)
        top.addWidget(self.title)
        top.addStretch(1)
        if grip is not None:
            grip.bind(self, self.title)
        for text, handler in (("⋯", self.configure), ("⛶", lambda: main._toggle_maximize(self)),
                              ("×", lambda: main._remove_panel(self))):
            button = CardAction()
            if text == "⋯":
                button.setIcon(plot_action_icon("more"))
                button.setToolTip(tr("配置组件","Configure component"))
                button.setEnabled(self.available)
            elif text == "×":
                button.setIcon(plot_action_icon("close"))
                button.setToolTip(tr("关闭", "Close"))
            if text == "⛶":
                self.max_btn = button
                self.set_maximized(False)
            button.clicked.connect(handler)
            top.addWidget(button)
        self.close_btn = button
        self.warning = QtWidgets.QLabel(tr("来源已变更，请复核绑定 ⋯","Source changed. Review bindings ⋯"))
        self.warning.setWordWrap(True)
        self.warning.hide()
        layout.addWidget(self.warning)
        self.view = None
        self.arm = None
        self.source = None
        self.permission = Event()
        self.held = False
        self.serial = 0
        self.future = None
        self.state = (None, np.eye(3))
        self.zero = np.eye(3)
        self.stamp = None
        self.changed = time.monotonic()
        self.last_send = 0
        self.pending_stream = Event()
        self.readout = QtWidgets.QLabel("—")
        self.readout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.readout.setWordWrap(True)
        self.readout.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        if not self.available:
            self.title.setReadOnly(True)
            self.readout.setText(tr("插件未启用 · 已保留布局和配置", "Plugin inactive · layout and settings kept"))
            layout.addWidget(self.readout, 1)
            manage = QtWidgets.QPushButton(tr("管理插件", "Manage plugins"))
            manage.clicked.connect(lambda: main.show_component_plugin(self.kind))
            layout.addWidget(manage)
            return
        if self.kind.startswith("meter:"):
            from app.plugins.meter import Meter
            self.meter = Meter(main, main.components.meters[self.kind])
            layout.addWidget(self.meter, 1)
            self.readout.setStyleSheet("font-size:13pt;font-weight:600")
        elif self.kind in ("imu","accel"):
            self.view = SpatialView()
            self.view.planar = self.options.get("planar", False)
            self.view.setToolTip(tr("左键旋转 · 中键平移 · 滚轮缩放 · 双击复位",
                                    "Left: rotate · Middle: pan · Wheel: zoom · Double-click: reset"))
            if self.kind == "accel":
                self.view.vector = np.zeros(3)
            layout.addWidget(self.view, 1)
            if self.kind == "imu":
                zero = QtWidgets.QPushButton(tr("姿态归零", "Zero attitude"))
                zero.clicked.connect(self._zero)
                layout.addWidget(zero)
        elif self.kind in ("button","slider"):
            self.arm = QtWidgets.QCheckBox(tr("启用控制", "Enable output"))
            self.arm.setChecked(False)
            self.arm.toggled.connect(self._armed)
            layout.addWidget(self.arm)
            if self.kind == "slider":
                self.target = QtWidgets.QLabel()
                self.target.setTextFormat(QtCore.Qt.TextFormat.PlainText)
                layout.addWidget(self.target)
                self.control = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
                self.control.valueChanged.connect(self._moving)
                self.control.sliderReleased.connect(self._commit_slider)
                self.control.actionTriggered.connect(self._keyboard)
                self.commit = QtCore.QTimer(self)
                self.commit.setSingleShot(True)
                self.commit.timeout.connect(self._commit_slider)
            else:
                self.control = QtWidgets.QPushButton()
                self.title.textChanged.connect(self.control.setText)
                self.control.pressed.connect(self._press)
                self.control.released.connect(self.release)
                self.control.clicked.connect(self._click)
            layout.addWidget(self.control)
            self.feedback = QtWidgets.QLabel()
            self.feedback.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            layout.addWidget(self.feedback)
            self.receipt.connect(self._receipt)
            self._reset_control()
        else:
            self.readout.setStyleSheet("font-size:18pt;font-weight:600")
        layout.addWidget(self.readout, 1 if self.kind == "value" else 0)
        if not self.bindings:
            self.readout.setText(tr("点击 ⋯ 配置", "Configure via ⋯"))

    def set_closable(self, enabled):
        self.close_btn.setVisible(enabled)

    def set_maximized(self, active):
        self.max_btn.setIcon(plot_action_icon("restore" if active else "expand", getattr(self,"action_ink","#cfd8dc")))
        self.max_btn.setToolTip(tr("还原","Restore") if active else tr("全屏","Fullscreen"))

    def to_dict(self):
        if not self.available:
            return deepcopy(self.cfg)
        return dict(self.cfg, title=self.title.text(), channels=[])

    def configure(self, checked=False, *, dropped=None):

        if not self.available:
            return
        if self.arm:
            self.arm.setChecked(False)
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.title.text())
        dialog.resize(460, 450)
        layout = QtWidgets.QVBoxLayout(dialog)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        content = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(content)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        opts = self.options
        fields = {}
        def add(key, label, default, choices=None):
            value = opts.get(key, default)
            if choices:
                field = QtWidgets.QComboBox()
                for token, name in choices:
                    field.addItem(name, token)
                field.setCurrentIndex(max(0, field.findData(value)))
            elif isinstance(default, bool):
                field = QtWidgets.QCheckBox()
                field.setChecked(bool(value))
            elif isinstance(default, (float,int)):
                field = QtWidgets.QDoubleSpinBox()
                field.setDecimals(6 if isinstance(default,float) else 0)
                field.setRange(-1e9, 1e9)
                field.setValue(float(value))
            else:
                field = QtWidgets.QLineEdit(str(value))
            fields[key] = field
            form.addRow(label, field)
            return field

        slots = []
        if self.kind in ("imu", "accel"):
            add("planar", tr("二维 XY 方向及轨迹", "2D XY direction and trail"), False)
        if self.kind == "imu":
            mode = add("mode", tr("输入", "Input"), "wxyz", [(x,x) for x in ("wxyz","xyzw","Euler","Fusion")])
            add("degrees", tr("角度用度（关闭为弧度）", "Degrees (off = radians)"), True)
            add("g", tr("加速度单位 g", "Acceleration in g"), True)
            labels = ["wxyz", "xyzw", "Roll Pitch Yaw", "Ax Ay Az Gx Gy Gz"]
            count = 6
        elif self.kind == "accel":
            add("g", tr("单位 g", "Units g"), True)
            add("range", tr("量程", "Range"), 2.0)
            add("remove", tr("去重力（需四元数）", "Remove gravity (quaternion)"), False)
            count = 7
        else:
            count = 1
        for i in range(count):
            binding = Binding(self.main, self.bindings[i] if i < len(self.bindings) else -1)
            slots.append(binding)
            form.addRow(("X","Y","Z","w","x","y","z")[i] if self.kind=="accel" else
                        tr("反馈", "Feedback") if self.arm else str(i+1), binding)
        if dropped is not None:
            free = next((slot for slot in slots if slot.currentData() == -1), slots[0])
            free.setCurrentIndex(dropped+1)
            free.setFocus()
        if self.kind == "imu":
            def relabel():
                names = labels[mode.currentIndex()]
                names = list(names) if " " not in names else names.split()
                for i, field in enumerate(slots):
                    form.labelForField(field).setText(names[i] if i < len(names) else "—")
                    field.setEnabled(i < len(names))
            mode.currentIndexChanged.connect(relabel)
            relabel()
        if self.arm:
            if self.kind == "button":
                add("mode", tr("触发", "Trigger"), "click", [("click",tr("单击","Click")),("hold",tr("按住","Hold")),("toggle",tr("切换","Toggle"))])
                add("release", tr("松开或关闭命令", "Release / off"), "")
            else:
                for key, label, default in (("min",tr("下限","Min"),0.),("max",tr("上限","Max"),100.),
                                             ("step",tr("步长","Step"),1.),("initial",tr("初值","Initial"),0.),
                                             ("precision",tr("小数位","Decimals"),2),("hz",tr("连续发送 Hz，0 为松手发送","Rate Hz, 0 on release"),0)):
                    add(key,label,default)
            add("text",tr("命令，变量 {value}","Command with {value}"),"")
            add("hex","HEX",False)
            add("ending",tr("结尾","Ending"),"",[(s,s or "—") for s in ("","\\n","\\r","\\r\\n")])
            presets = QtWidgets.QComboBox()
            presets.addItem(tr("从预设复制", "Copy preset"))
            for item in self.main.command_presets.presets:
                presets.addItem(item["name"],item)
            def preset():
                item = presets.currentData()
                if item:
                    fields["text"].setText(item["text"])
                    fields["hex"].setChecked(item["hex"])
                    fields["ending"].setCurrentIndex(fields["ending"].findData(item["ending"]))
            presets.currentIndexChanged.connect(preset)
            form.addRow(presets)
        add("unit",tr("显示单位","Display unit"),self.meter.spec["unit"] if self.meter else "")
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        def save():
            result = {}
            for key, field in fields.items():
                if isinstance(field, QtWidgets.QComboBox):
                    result[key] = field.currentData()
                elif isinstance(field, QtWidgets.QCheckBox):
                    result[key] = field.isChecked()
                elif isinstance(field, QtWidgets.QDoubleSpinBox):
                    result[key] = field.value() if field.decimals() else int(field.value())
                else:
                    result[key] = field.text()
            try:
                validate_options(self.kind, result)
                if self.arm:
                    payload(result, 1)
                    if result.get("mode") in ("hold","toggle"):
                        payload(result, 0, True)
            except ValueError as exc:
                QtWidgets.QMessageBox.warning(dialog, self.title.text(), str(exc))
                return
            self.options = self.cfg["options"] = result
            self.bindings = self.cfg["bindings"] = [slot.currentData() for slot in slots]
            self.cfg["source"] = self.source_key()
            self.cfg["names"] = [self.main.channel_names[i] if i>=0 else "" for i in self.bindings]
            self.reset()
            self.main._schedule_save()
            dialog.accept()
        buttons.accepted.connect(save)
        dialog.exec()
        dialog.deleteLater()

    def source_key(self):
        worker = self.main.worker
        return [worker.port if isinstance(worker, SerialWorker) else self.main.port_combo.currentData(),
                self.main.protocol_combo.currentData(), self.main.channel_count]

    def _zero(self):
        self.view.trail.clear()
        self.zero = self.view.matrix.T @ self.zero
        self.stamp = None

    def reset(self):
        self.stamp = None
        self.zero = np.eye(3)
        self.state = (None, np.eye(3))
        self.future = None
        if self.view:
            self.view.planar = self.options.get("planar", False)
            self.view.trail.clear()
            self.view.matrix = np.eye(3)
            self.view.vector = np.zeros(3) if self.kind == "accel" else None
            self.view.update()
        if self.meter:
            self.meter.display(None)
        if self.available:
            self.readout.setText("—")
        if self.arm:
            self._reset_control()

    def _reset_control(self):
        self.arm.setChecked(False)
        self.control.setEnabled(False)
        self.arm.setEnabled(False)
        if self.kind == "button":
            self.control.setCheckable(self.options.get("mode") == "toggle")
            self.control.setChecked(False)
            self.control.setText(self.title.text())
        else:
            lo, hi, step = self.limits()
            with QtCore.QSignalBlocker(self.control):
                self.control.setRange(0, round((hi-lo)/step))
                self.control.setValue(round((self.options.get("initial",lo)-lo)/step))
            self._show_target()
        self.readout.setText(tr("未启用", "Disarmed"))

    def limits(self):
        o = self.options
        return o.get("min",0.), o.get("max",100.), o.get("step",1.)

    def _armed(self, armed):
        if armed:
            self.permission = Event()
            self.permission.set()
        else:
            self.permission.clear()
            self.release()
            self.readout.setText(tr("未启用","Disarmed"))
            if self.kind == "slider":
                self.commit.stop()
        self.control.setEnabled(armed)
        if armed:
            self.readout.setText(tr("已启用", "Armed"))

    def _press(self):
        if self.options.get("mode") == "hold" and not self.held:
            self.held = self.send(1)

    def release(self):
        if self.held:
            self.held = False
            self.send(0, True)

    def _click(self, checked):
        mode = self.options.get("mode", "click")
        if mode != "hold":
            self.send(int(checked) if mode=="toggle" else 1, mode=="toggle" and not checked)

    def _keyboard(self):
        if not self.control.isSliderDown():
            self.commit.start(120)

    def _show_target(self):
        lo, hi, step = self.limits()
        value = min(hi,lo+self.control.value()*step)
        self.target.setText(tr("目标 ","Target ") + f"{value:.{self.options.get('precision',2)}f} " + self.options.get("unit",""))

    def _moving(self):
        self._show_target()
        hz = self.options.get("hz", 0)
        if hz and self.control.isSliderDown() and time.monotonic()-self.last_send >= 1/hz:
            if not self.pending_stream.is_set():
                self._commit_slider(stream=True)

    def _commit_slider(self, stream=False):
        if self.arm.isChecked():
            lo, hi, step = self.limits()
            self.send(min(hi, lo + self.control.value()*step), stream=stream)

    def send(self, value, release=False, stream=False):
        source = self.main.worker
        if source is not self.source or not isinstance(source, SerialWorker) or (not release and not self.arm.isChecked()):
            return False
        try:
            data = payload(self.options, value, release)
        except ValueError as exc:
            self.readout.setText(str(exc))
            return False
        self.last_send = time.monotonic()
        self.serial += 1
        serial = self.serial
        pending = self.pending_stream
        if stream:
            pending.set()
        def complete(state, count):
            if stream:
                pending.clear()
            try:
                self.receipt.emit(state, serial)
            except RuntimeError:
                pass
        accepted = source.send(data, completed=complete,
                               permitted=None if release else self.permission.is_set, origin="UI " + self.title.text()[:24])
        if stream and not accepted:
            pending.clear()
        self.readout.setText(tr("排队中", "Queued") if accepted else tr("未送达", "Not delivered"))
        return accepted

    def _receipt(self, state, serial):
        if serial == self.serial:
            self.readout.setText(tr("已发送 · 未确认", "Sent · unconfirmed") if state=="sent" else state)

    def hideEvent(self, event):
        if self.arm:
            self.arm.setChecked(False)
        super().hideEvent(event)

    def refresh(self, stamp, values, buffer, source):
        if not self.available:
            return
        mismatch = bool(self.cfg.get("source") and buffer is self.main.buffer
                        and self.cfg["source"] != self.source_key())
        self.warning.setVisible(mismatch)
        if self.arm:
            if self.source is not source:
                self.serial += 1
                self._reset_control()
                self.source = source
            ready = not mismatch and isinstance(source, SerialWorker) and source.running and bool(self.options.get("text"))
            if not ready and self.arm.isChecked():
                self.arm.setChecked(False)
            self.arm.setEnabled(ready)
            if stamp != self.stamp:
                self.stamp = stamp
                self.changed = time.monotonic()
            if time.monotonic()-self.changed > .5:
                self.feedback.setText(tr("反馈超时","Stale feedback") if any(i>=0 for i in self.bindings) else "")
            elif self.bindings and values is not None and 0 <= self.bindings[0] < len(values):
                self.feedback.setText(tr("反馈 ", "Feedback ") + f"{values[self.bindings[0]]:g} " + self.options.get("unit",""))
            else:
                self.feedback.clear()
            return
        if not self.available:
            return
        now = time.monotonic()
        if stamp is None or values is None or (stamp == self.stamp and not (self.future and self.future.done())):
            if self.stamp is not None and now-self.changed > 0.5:
                self.readout.setText(tr("断流 ", "Stale ") + f"{now-self.changed:.1f} s")
            return
        if self.stamp is not None and stamp < self.stamp:
            self.reset()
        self.stamp = stamp
        self.changed = now
        mode = self.options.get("mode","wxyz")
        count = 1
        if self.kind == "imu":
            count = {"Euler":3,"Fusion":6}.get(mode,4)
        elif self.kind == "accel":
            count = 7 if self.options.get("remove") else 3
        slots = self.bindings[:count]
        if len(slots)!=count or any(i<0 or i>=len(values) for i in slots):
            self.readout.setText(tr("未绑定 · 点击 ⋯", "Unbound · click ⋯"))
            return
        v = values[slots].astype(float)
        if not np.all(np.isfinite(v)):
            if self.meter:
                self.meter.display(None)
            self.readout.setText(tr("无效样本", "Invalid sample"))
            return
        unit = self.options.get("unit","")
        if self.meter:
            spec = self.meter.spec
            self.meter.display(float(v[0]))
            self.readout.setText(f"{v[0]:.{spec['precision']}f} {unit or spec['unit']}")
            return
        if self.kind == "value":
            self.readout.setText(f"{v[0]:.6g} {unit}")
            return
        gravity = 1 if self.options.get("g",True) else 9.80665
        try:
            if self.kind == "accel":
                vec = v[:3]
                if count == 7:
                    vec = quaternion(v[3:]) @ vec - [0,0,gravity]
                self.view.vector = np.clip(vec / self.options.get("range",2),-100,100)
                self.view.trail = self.view.trail[-59:] + [self.view.vector]
                self.readout.setText(f"X {vec[0]:.3f}   Y {vec[1]:.3f}   Z {vec[2]:.3f}   |a| {np.linalg.norm(vec):.3f} " + ("g" if gravity==1 else "m/s²"))
            else:
                if mode == "Fusion":
                    if self.future is not None:
                        if not self.future.done():
                            return
                        self.state = self.future.result()
                        self.future = None
                    last, matrix = self.state
                    start = stamp-0.25 if last is None else math.nextafter(float(last), math.inf)
                    times, rows = buffer.snapshot_range(start, stamp, max_rows=4097, channels=slots) if start <= stamp else (None,None)
                    if times is not None:
                        if len(times)>4096:
                            self.state = (None,np.eye(3))
                            self.readout.setText(tr("融合积压，重新初始化", "Fusion backlog, resetting"))
                            return
                        self.future = POOL.submit(fuse,times,rows,self.state,self.options.get("degrees",True),gravity)
                    if last is None:
                        return
                elif mode == "Euler":
                    matrix = rotation(*(np.radians(v) if self.options.get("degrees",True) else v))
                else:
                    matrix = quaternion(np.roll(v,1) if mode == "xyzw" else v)
                self.view.matrix = self.zero @ matrix
                if self.view.planar:
                    self.view.trail = self.view.trail[-59:] + [self.view.matrix[:, 0].copy()]
                r,p,y = np.degrees(angles(self.view.matrix))
                self.readout.setText(f"Roll {r:.1f}°   Pitch {p:.1f}°   Yaw {y:.1f}°")
            self.view.update()
        except ValueError:
            self.readout.setText(tr("无效姿态", "Invalid orientation"))


def validate_options(kind, opts):
    for key in ("text","release","unit","ending","mode"):
        if not isinstance(opts.get(key,""),str) or len(opts.get(key,"")) > 8192:
            raise ValueError("Invalid component option")
    if type(opts.get("precision",2)) is not int or not 0 <= opts.get("precision",2) <= 9:
        raise ValueError("Invalid precision")
    for name in ("min","max","step","initial","range","precision","hz"):
        value = opts.get(name, 0)
        if type(value) not in (float,int) or abs(value)>1e9 or not math.isfinite(value):
            raise ValueError("Invalid numeric value")
    for key in ("hex","degrees","remove","g","planar"):
        if key in opts and type(opts[key]) is not bool:
            raise ValueError("Invalid option")
    modes = {"imu": ("wxyz","xyzw","Euler","Fusion"), "button": ("hold","toggle","click")}
    if "mode" in opts and kind in modes and opts["mode"] not in modes[kind]:
        raise ValueError("Invalid mode")
    if opts.get("range",2) < 1e-6:
        raise ValueError("Range must be positive")
    if kind == "slider":
        lo, hi, step = opts.get("min",0), opts.get("max",100), opts.get("step",1)
        if not lo <= opts.get("initial",lo) <= hi or step <= 0 or not 1 <= (hi-lo)/step <= 1000000:
            raise ValueError("Invalid slider range")
        if type(opts.get("precision",2)) is not int or not 0 <= opts.get("precision",2) <= 9 or not 0 <= opts.get("hz",0) <= 20:
            raise ValueError("Invalid precision or rate")
