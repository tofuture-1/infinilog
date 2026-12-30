"""Plot overlays and raw-sample measurements shared by the UI and AI tools."""
import csv
import math
import os
from pathlib import Path
import tempfile
import threading
import time
import zlib

from PySide6 import QtWidgets as W, QtCore, QtGui
import pyqtgraph as pg
from app.core.scope_sources import FIELDS, normalized, label as source_label, statistics, key
from app.core.plot_sampling import peak_samples
from app.ui.localization import tr


ZH_FIELDS = {
    "dm": ("位置 rad","速度 rad/s","力矩 N·m","MOS °C","线圈 °C","状态码"),
    "dji": ("单圈角 °","转速 rpm","电流 raw","温度 °C","编码器","输出 rpm","输出角 °"),
}


def label(spec):
    name = source_label(spec)
    if spec["kind"] in ZH_FIELDS:
        prefix, field = name.rsplit(" · ", 1)
        return prefix+" · "+tr(ZH_FIELDS[spec["kind"]][spec["field"]], field)
    return name


def source_color(main, spec):
    name = source_label(spec)
    value = getattr(main, "cfg", {}).get("source_colors", {}).get(name)
    if value and QtGui.QColor.isValidColor(value):
        return value
    # Keep related rows distinct and use the same palette for plot and sidebar.
    if spec.get("kind") == "signal":
        index = zlib.crc32(name.encode("utf-8"))
    else:
        group = name.split(" · ", 1)[0]
        index = zlib.crc32(group.encode("utf-8")) + int(spec.get("field", 0))
    colors = getattr(main, "channel_palette", None)
    if colors:
        return colors[index % min(18, len(colors))]
    return "#779FDF"


def configure(panel, specs, save=True):
    if not isinstance(specs,list) or len(specs)>12:
        raise ValueError(tr("每幅波形最多 12 个附加通道", "Maximum 12 overlays"))
    sources = []
    for spec in specs:
        s = normalized(spec)
        if s not in sources:
            sources.append(s)
    for curve in panel.extra:
        panel.plot.removeItem(curve)
    for index in list(panel.readout_items):
        if index < 0:
            panel.plot.removeItem(panel.readout_items.pop(index))
    panel.sources = sources
    panel.extra = []
    for i, spec in enumerate(sources):
        color = spec.get("color") or source_color(panel.window(), spec)
        curve = panel.plot.plot(pen=pg.mkPen(color, width=1.6), connect="finite")
        curve.setVisible(spec.get("display") != "bar")
        panel.extra.append(curve)
    panel._update_bar_controls()
    panel._bar_render_key = None
    panel.extra_cache = {}
    panel._rebuild_legend()
    panel._update_count()
    if save:
        panel.changed.emit()


def render(main, panel, start, end, budget):
    for s,curve in zip(panel.sources,panel.extra):
        if s.get("display") == "bar":
            continue
        m = main.scope.motors.get(key(s)) if s["kind"]!="math" else None
        version = (id(m),m.buffer.next_index,main.scope.clock) if m else main.buffer.latest_ts()
        cache_key = (start,end,budget,version)
        if panel.extra_cache.get(curve)==cache_key:
            continue
        panel.extra_cache[curve] = cache_key
        t,y = main.data_bus.read("scope", s, start, end)
        if t is None:
            curve.clear()
        else:
            x,v = peak_samples(t,y[None,:],budget)
            curve.setData(x.reshape(-1),v.reshape(-1))


def page_spec(page, field):
    return normalized(dict(kind="dm" if page.dm else "dji", model=page.model.currentIndex(),
                           motor=page.motor.value(), rx=page.address.value(), field=field,
                           limits=[x.value() for x in page.limits],
                           ratio=page.ratio.value() if not page.dm else 1,
                           direction=-1 if not page.dm and page.reverse.isChecked() else 1))


def add_motor(page):
    main = page.main
    plots = main.panels
    if not plots:
        W.QMessageBox.information(page,"INFINILOG",tr("请先在当前工作区添加波形", "Add a plot to this workspace first"))
        return
    names = [f"{i+1} · {p.title()}" for i,p in enumerate(plots)]
    choice,ok = W.QInputDialog.getItem(page,tr("加入波形","Add to plot"),page.names[page.index],names,0,False)
    if ok:
        panel = plots[names.index(choice)]
        try:
            configure(panel, [*panel.sources,page_spec(page,page.index)])
            main.workbench_tabs.setCurrentIndex(0)
        except ValueError as exc:
            W.QMessageBox.warning(page,"INFINILOG",str(exc))


def math_value(spec, values):
    a, b = spec["a"], spec["b"]
    if values is None or max(a, b) >= len(values):
        return math.nan
    return (float(values[a]) - (float(values[b]) if b >= 0 else 0.)) * spec["scale"] + spec["offset"]


class MathSourceForm(W.QWidget):
    """Preview from one sample, independent of the history size."""
    def __init__(self, main):
        super().__init__()
        self.main = main
        grid = W.QGridLayout(self)
        self.name = W.QLineEdit()
        self.name.setMaxLength(32)
        self.name.setPlaceholderText(tr("留空使用公式", "Use formula when blank"))
        self.unit = W.QLineEdit()
        self.unit.setMaxLength(12)
        self.a, self.b = W.QComboBox(), W.QComboBox()
        names = main.channel_names[:main.channel_count]
        self.a.addItems(names)
        self.b.addItems([tr("不相减", "None"), *names])
        self.scale, self.offset = W.QDoubleSpinBox(), W.QDoubleSpinBox()
        for spin, limit in ((self.scale, 1e6), (self.offset, 1e9)):
            spin.setDecimals(6)
            spin.setRange(-limit, limit)
        self.scale.setValue(1)
        self.display = W.QComboBox()
        self.display.addItems([tr("曲线", "Line"), tr("柱形", "Bar")])
        self.color = W.QPushButton()
        self.color.clicked.connect(self.choose_color)
        self._manual_color = False
        self.a.currentIndexChanged.connect(self._default_color)
        self._default_color(self.a.currentIndex())
        fields = [(tr("名称", "Name"), self.name), (tr("单位", "Unit"), self.unit),
                  (tr("输入 A", "Input A"), self.a), (tr("减去 B", "Subtract B"), self.b),
                  (tr("系数", "Scale"), self.scale), (tr("偏移", "Offset"), self.offset),
                  (tr("显示", "Display"), self.display), (tr("颜色", "Color"), self.color)]
        for i, (text, widget) in enumerate(fields):
            row, col = divmod(i, 2)
            grid.addWidget(W.QLabel(text), row, 2*col)
            grid.addWidget(widget, row, 2*col+1)
            widget.setMinimumWidth(80)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.preview = W.QLabel()
        self.preview.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.preview.setWordWrap(True)
        grid.addWidget(self.preview, 4, 0, 1, 4)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(200)
        self.refresh()

    def _default_color(self, index):
        if not self._manual_color:
            palette = getattr(self.main, "channel_palette", ())
            self.set_color(palette[index] if 0 <= index < len(palette) else "#779FDF", manual=False)

    def set_color(self, value, manual=True):
        self._manual_color = manual
        self.color.setText(value)
        swatch = QtGui.QPixmap(14, 14)
        swatch.fill(QtGui.QColor(value))
        self.color.setIcon(QtGui.QIcon(swatch))

    def choose_color(self):
        value = self.main.pick_channel_color(self.color.text(), self)
        if value.isValid():
            self.set_color(value.name())

    def spec(self):
        return dict(kind="math", name=self.name.text(), a=self.a.currentIndex(),
                    b=self.b.currentIndex()-1, scale=self.scale.value(), offset=self.offset.value(),
                    unit=self.unit.text(), color=self.color.text(),
                    display="bar" if self.display.currentIndex() else "line")

    def refresh(self):
        spec = self.spec()
        _, values = self.main.data_bus.read("latest")
        value = math_value(spec, values)
        result = f"{value:.6f}".rstrip("0").rstrip(".") if math.isfinite(value) else "—"
        self.preview.setText(tr("最新值", "Latest") + f"   {result} {spec['unit']}    ·    "
                             + tr("(A − B) × 系数 + 偏移", "(A − B) × scale + offset"))


def edit(main, panel):
    dialog = W.QDialog(main)
    dialog.setWindowTitle(tr("数据源 · ", "Data sources · ") + panel.title())
    layout = W.QVBoxLayout(dialog)
    tabs = W.QTabWidget()
    dialog.resize(620, 430)
    layout.addWidget(tabs)
    math_page = MathSourceForm(main)
    tabs.addTab(math_page, tr("计算通道", "Math"))
    options = [math_page.spec]
    for page in main.can_panel.motor_pages.values():
        box = W.QListWidget()
        box.addItems(page.names)
        box.setCurrentRow(page.index)
        tabs.addTab(box,f"{page.model.currentText()} · ID {page.motor.value()}")
        options.append(lambda p=page,w=box: page_spec(p,w.currentRow()))
    if main.can_panel.mounted and main.can_panel.decoder:
        signals = list(main.can_panel.decoder)
        fields = W.QListWidget()
        fields.addItems([label(normalized(dict(kind="signal",signal=f))) for f in signals])
        fields.setCurrentRow(0)
        tabs.addTab(fields,tr("CAN 信号","CAN signals"))
        options.append(lambda:dict(kind="signal",signal=signals[fields.currentRow()]))
    hint = W.QLabel(tr("先点添加，再应用到图卡。移除仅影响本图卡，原始数据保持不变。",
                       "Add fields, then apply. Removing a field only affects this plot."))
    hint.setWordWrap(True)
    layout.addWidget(hint)
    specs = list(panel.sources)
    items = W.QListWidget()
    items.setMinimumHeight(70)
    def list_item(source):
        item = W.QListWidgetItem(label(source))
        if source.get("color"):
            item.setForeground(QtGui.QColor(source["color"]))
        if source["kind"] == "math":
            mode = tr("柱形", "Bar") if source.get("display") == "bar" else tr("曲线", "Line")
            item.setText(f"{mode}   ·   {item.text()}")
        return item

    for source in specs:
        items.addItem(list_item(source))
    layout.addWidget(items)
    row = W.QHBoxLayout()
    layout.addLayout(row)

    def append():
        try:
            spec = normalized(options[tabs.currentIndex()]())
            if spec in specs:
                items.setCurrentRow(specs.index(spec))
                hint.setText(tr("该数据源已在列表中。", "This source is already in the list."))
                return
            if len(specs) >= 12:
                hint.setText(tr("每张图卡最多添加 12 个数据源。", "Maximum 12 sources per plot."))
                return
            specs.append(spec)
            items.addItem(list_item(spec))
            items.setCurrentRow(len(specs)-1)
            hint.setText(tr("点击应用保存到当前图卡。", "Apply to save to this plot."))
        except ValueError as exc:
            W.QMessageBox.warning(dialog,"INFINILOG",str(exc))

    def remove():
        i = items.currentRow()
        if i >= 0:
            specs.pop(i)
            items.takeItem(i)

    for title,fn in [(tr("添加","Add"),append),(tr("移除","Remove"),remove),
                     (tr("取消","Cancel"),dialog.reject),(tr("应用","Apply"),dialog.accept)]:
        btn = W.QPushButton(title)
        btn.clicked.connect(fn)
        row.addWidget(btn)
    if dialog.exec():
        configure(panel, specs)
    math_page.timer.stop()
    dialog.deleteLater()


def limits(panel):
    return tuple(sorted(panel.region.getRegion() if panel.region.isVisible() else panel.plot.viewRange()[0]))


def report(main,panel,a,b):
    return {"range_s":[a,b], "delta_s":b-a, "inverse_s":1/(b-a) if b>a else None,
            "channels":[dict(name=name, source=source, **statistics(t,y)) for name,t,y,source in main.scope.series(panel,a,b)],
            "quality":main.scope.quality()}


def measure(main,panel):
    if not panel.region.isVisible():
        panel._toggle_region()
    box = W.QDialog(main)
    box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
    box.setWindowTitle(tr("选区测量","Selection measurements"))
    layout = W.QVBoxLayout(box)
    info = W.QLabel()
    layout.addWidget(info)
    fields = ["name","count","delta","minimum","maximum","mean","peak_to_peak","rms"]
    table = W.QTableWidget(0,len(fields))
    table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setHorizontalHeaderLabels([tr("通道","Channel"),"N","ΔY","Min","Max",tr("均值","Mean"),"P-P","RMS"])
    layout.addWidget(table)
    timer = QtCore.QTimer(box)
    timer.setSingleShot(True)
    def refresh():
        a,b = limits(panel)
        data = report(main,panel,a,b)
        info.setText(f"A {a:.6f} s    B {b:.6f} s    ΔT {b-a:.6f} s    1/ΔT {data['inverse_s'] or 0:.5g} Hz")
        table.setRowCount(len(data["channels"]))
        for i,entry in enumerate(data["channels"]):
            for j,k in enumerate(fields):
                x = entry.get(k,"—")
                table.setItem(i,j,W.QTableWidgetItem(f"{x:.7g}" if isinstance(x,float) else str(x)))
        table.resizeColumnsToContents()
    timer.timeout.connect(refresh)
    def schedule():
        timer.start(130)
    panel.region.sigRegionChanged.connect(schedule)
    panel.destroyed.connect(box.close)
    def cleanup():
        timer.stop()
        try:
            panel.region.sigRegionChanged.disconnect(schedule)
        except RuntimeError:
            pass
    box.finished.connect(cleanup)
    refresh()
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().setVisible(False)
    box.resize(min(820,box.screen().availableGeometry().width()-20),max(144,min(400,105+table.rowCount()*30)))
    box.show()


def write_csv(path, series, clock):
    dest = Path(path)
    with tempfile.NamedTemporaryFile("w",encoding="utf-8-sig",newline="",delete=False,dir=dest.parent) as f:
        tmp = Path(f.name)
        try:
            out = csv.writer(f)
            out.writerow(["time_s","channel","value","can_monotonic_s"])
            for name,t,y,source in series:
                motor = source in ("dm","dji","signal")
                host = clock.to_host(t) if motor else None
                for i,(x,v) in enumerate(zip(t,y)):
                    if math.isfinite(v):
                        out.writerow([f"{x:.9f}",name,float(v),f"{host[i]:.9f}" if motor else ""])
            f.close()
            os.replace(tmp,dest)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def export(main,panel,path=None,span=None):
    if getattr(main,"scope_writer",None) and main.scope_writer.is_alive():
        raise ValueError(tr("正在导出", "Export in progress"))
    series = list(main.scope.series(panel,*(span or limits(panel))))
    if not series:
        raise ValueError(tr("没有可导出的数据","No samples"))
    clock = main.scope.clock
    if not path:
        path = W.QFileDialog.getSaveFileName(main,tr("导出多源数据","Export sources"),"scope.csv","CSV (*.csv)")[0]
        if not path:
            return
    def save():
        try:
            write_csv(path,series,clock)
            main.scope_export = dict(status="done", path=str(path))
            main.scope_result = str(path)
        except Exception as exc:
            main.scope_export = dict(status="failed", error=str(exc))
            main.scope_result = str(exc)
    main.scope_export = dict(status="writing",path=str(path))
    main.scope_result = ""
    main.scope_writer = threading.Thread(target=save)
    main.scope_writer.start()
    main.statusBar().showMessage(tr("正在导出多源数据…","Exporting…"))
    return str(path)


def menu(main,panel,root):
    root.addAction(tr("数据源", "Data sources"),lambda: edit(main,panel))
    root.addAction(tr("双游标与选区统计","Cursors and statistics"),lambda: measure(main,panel))
    def run_export():
        try:
            export(main,panel)
        except ValueError as exc:
            main.statusBar().showMessage(str(exc),5000)
    root.addAction(tr("导出多源 CSV…","Export multi-source CSV…"),run_export)
    root.addAction(tr("复制波形图","Copy plot"),lambda: W.QApplication.clipboard().setPixmap(panel.plot.grab()))
    def reset():
        panel.follow_width = main.window_spin.value()
        panel.follow.setChecked(True)
        panel.auto_y.setChecked(True)
        panel._on_auto_y(True)
        main._update_plots_from_buffer()
    root.addAction(tr("恢复实时视图","Reset live view"),reset)

SOURCE_MIME = "application/x-infinilog-source"


class SourceLabelDelegate(W.QStyledItemDelegate):
    """Selection is painted once across the row, not around individual cells."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        state = W.QStyle.StateFlag
        option.state &= ~(state.State_Selected | state.State_HasFocus | state.State_MouseOver)


class SourceTree(W.QTreeWidget):
    """A local drag carries a validated source spec, never serialized device handles."""
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setHeaderHidden(True)
        self.setItemDelegate(SourceLabelDelegate(self))
        self.setColumnCount(2)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1,W.QHeaderView.ResizeMode.ResizeToContents)
        self.setMinimumHeight(56)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Expanding)
        self.setIndentation(14)
        self.setIconSize(QtCore.QSize(11, 11))
        self.setDragEnabled(True)
        self.setUniformRowHeights(True)
        self.setToolTip(tr("展开后拖入波形。已绑定的电机在切换 ID 后仍可查看。",
                           "Expand to drag onto a plot. Bound motors remain available when ID changes."))
        self.rows = []
        self.signature = None
        self.query = ""
        self.saved_groups = main.cfg.get("source_expansion", {})
        if not isinstance(self.saved_groups, dict):
            self.saved_groups = {}
        self.setAnimated(True)
        self.itemExpanded.connect(self._remember)
        self.itemCollapsed.connect(self._remember)
        self.itemDoubleClicked.connect(self.choose_color)
        self.setVisible(False)

    def drawRow(self, painter, option, index):
        state = W.QStyle.StateFlag
        selected = self.selectionModel().isSelected(index)
        hover = option.state & state.State_MouseOver
        if selected or hover:
            painter.save()
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            tint = QtGui.QColor(self.property("rowAccent") or "#779FDF")
            base = QtGui.QColor(self.property("rowBase") or "#111925")
            weight = .22 if selected else .1
            tint = QtGui.QColor.fromRgbF(*(
                a * weight + b * (1 - weight)
                for a, b in zip(tint.getRgbF()[:3], base.getRgbF()[:3])
            ))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(option.rect.adjusted(1, 1, -1, -1), 5, 5)
            painter.restore()
        clean = W.QStyleOptionViewItem(option)
        clean.state &= ~(state.State_HasFocus | state.State_Selected | state.State_MouseOver)
        super().drawRow(painter, clean, index)

    def groups(self):
        return [self.topLevelItem(i) for i in range(self.topLevelItemCount())]

    def expansion(self):
        return self.saved_groups.copy()

    def _remember(self, item):
        if not self.query and item.parent() is None:
            self.saved_groups[item.text(0)] = item.isExpanded()
            self.main._schedule_save()

    def toggle_groups(self):
        collapse = any(g.isExpanded() and not g.isHidden() for g in self.groups())
        self.collapseAll() if collapse else self.expandAll()

    def filter_rows(self, text):
        self.query = text.strip().casefold()
        with QtCore.QSignalBlocker(self):
            for group in self.groups():
                matched = self.query in group.text(0).casefold()
                shown = False
                for j in range(group.childCount()):
                    row = group.child(j)
                    visible = matched or self.query in row.text(0).casefold()
                    row.setHidden(not visible)
                    shown |= visible
                group.setHidden(not shown)
                group.setExpanded(True if self.query else self.saved_groups.get(group.text(0), True))

    def style_row(self, item, color):
        item.setForeground(0, color)
        chip = QtGui.QPixmap(11, 11)
        chip.fill(color)
        item.setIcon(0, QtGui.QIcon(chip))
        font = self.font()
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        item.setFont(0, font)
        item.setFont(1, self.font())

    def choose_color(self, item, column):
        if not item.parent() or column:
            return
        spec = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
        color = self.main.pick_channel_color(item.foreground(0).color().name(), self)
        if not color.isValid():
            return
        name = source_label(spec)
        self.main.cfg.setdefault("source_colors", {})[name] = color.name()
        self.style_row(item, color)
        for panel in self.main._all_panels():
            for j, (src, curve) in enumerate(zip(panel.sources, panel.extra)):
                if source_label(src) == name:
                    curve.setPen(pg.mkPen(color, width=1.6))
                    if -1-j in panel.readout_items:
                        panel.readout_items[-1-j].setColor(color)
        self.main._schedule_save()

    def startDrag(self, actions):
        item = self.currentItem()
        if not item or item.parent() is None:
            return
        self.spec = item.data(0,QtCore.Qt.ItemDataRole.UserRole)
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()
        mime.setData(SOURCE_MIME,b"source")
        drag.setMimeData(mime)
        drag.exec(QtCore.Qt.DropAction.CopyAction)
        drag.deleteLater()

    def refresh(self):
        from app.ui.localization import is_english
        active = {}
        for page in self.main.can_panel.motor_pages.values():
            spec = page_spec(page,0)
            active[key(spec)] = spec
        for motor in self.main.scope.motors.values():
            if motor.spec["kind"] != "signal":
                active[key(motor.spec)] = motor.spec
        if self.main.can_panel.mounted:
            for f in self.main.can_panel.decoder:
                spec = normalized(dict(kind="signal",signal=f))
                active[key(spec)] = spec
        signature = tuple(active)
        if signature != self.signature:
            expanded = {name for name, value in self.saved_groups.items() if value}
            self.clear()
            self.rows.clear()
            self.signature = signature
            self.setVisible(bool(active))
            self.main.empty_sources.setVisible(not active)
            signals = {}
            for k,spec in active.items():
                if spec["kind"] == "signal":
                    title,field = label(spec).split(" · ",1)
                    if title not in signals:
                        group = signals[title] = W.QTreeWidgetItem(self,[title])
                        group.setFirstColumnSpanned(True)
                        group.setExpanded(title in expanded)
                    child = W.QTreeWidgetItem(signals[title],[field,"—"])
                    child.setData(0,QtCore.Qt.ItemDataRole.UserRole,spec)
                    self.rows.append((child,k,0))
                    continue
                group = W.QTreeWidgetItem(self,[label(spec).split(" · ")[0]])
                group.setFirstColumnSpanned(True)
                group.setExpanded(group.text(0) in expanded)
                fields = FIELDS if is_english() else ZH_FIELDS
                for i,title in enumerate(fields[spec["kind"]]):
                    child = W.QTreeWidgetItem(group,[title,"—"])
                    child.setData(0,QtCore.Qt.ItemDataRole.UserRole,dict(spec,field=i))
                    self.rows.append((child,k,i))
            font = self.font()
            font.setBold(True)
            for group in self.groups():
                group.setFont(0, font)
            self.filter_rows(self.query)
            for child, _, _ in self.rows:
                spec = child.data(0, QtCore.Qt.ItemDataRole.UserRole)
                self.style_row(child, QtGui.QColor(source_color(self.main, spec)))
                child.setToolTip(0, tr("拖入波形 · 双击换色", "Drag to a plot · Double-click to recolor"))
                child.setTextAlignment(1, QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        for child,k,i in self.rows:
            if not child.parent().isExpanded():
                continue
            motor = self.main.scope.motors.get(k)
            val = motor.last[1][i] if motor and motor.last else float("nan")
            text = f"{val:.5g}" if math.isfinite(val) else "—"
            if child.text(1)!=text:
                child.setText(1,text)


def show_quality(main):
    box = W.QDialog(main)
    box.setWindowTitle(tr("数据质量","Data quality"))
    box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
    layout = W.QVBoxLayout(box)
    text = W.QPlainTextEdit()
    text.setReadOnly(True)
    layout.addWidget(text)
    timer = QtCore.QTimer(box)
    def refresh():
        q = main.scope.quality()
        lines = [tr("串口帧 / 解析重同步","Serial frames / parser resyncs")+f"    {q['serial_frames']} / {q['resyncs']}",
                 tr("CSV 已写行数 / 排队批次","CSV rows / queued batches")+f"    {q['csv_rows']} / {q['queued']}",
                 tr("CAN 帧 / 接收丢弃 / 异常","CAN frames / dropped / invalid")+f"    {q['can_frames']} / {q['can_dropped']} / {q['anomalies']}",
                 tr("CAN 对齐至串口时间轴","CAN to serial time correction")+f"    {q['clock_correction_ms']:+.2f} ms",
                 tr("信号解析错误","Signal errors")+f"    {q['errors']}",
                 tr("订阅积压 / 流覆盖","Subscriber backlog / missed")+f"    {q['backlog']} / {q['missed']}",""]
        for m in q["motors"]:
            age = str(m["age_s"])+" s" if m["age_s"] is not None else "—"
            lines.append(f"{m['kind'].upper()} {m['id']} · RX 0x{m['rx']:X}    {age}")
            lines.append(tr("断流 / 乱序 / 滚动覆盖","Gaps / out of order / expired")
                         +f"    {m['gaps']} / {m['out_of_order']} / {m['overwritten']}")
        lines.extend(["",tr("滚动覆盖只表示历史窗口淘汰旧值。设备端丢帧需结合序号核对。","Expired data left the history ring. Check device sequence numbers for upstream losses.")])
        text.setPlainText("\n".join(lines))
    timer.timeout.connect(refresh)
    timer.start(500)
    refresh()
    box.resize(500,330)
    box.show()
