"""Plot overlays and raw-sample measurements shared by the UI and AI tools."""
import csv
import math
import os
from pathlib import Path
import tempfile
import threading
import time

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
    panel.sources = sources
    panel.extra = [panel.plot.plot(pen=pg.mkPen(pg.intColor(i+2, hues=14, values=1, maxValue=225), width=1.6),
                                  connect="finite") for i in range(len(sources))]
    panel.extra_cache = {}
    panel._rebuild_legend()
    panel._update_count()
    if save:
        panel.changed.emit()


def render(main, panel, start, end, budget):
    for s,curve in zip(panel.sources,panel.extra):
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


def edit(main,panel):
    dialog = W.QDialog(main)
    dialog.setWindowTitle(tr("附加通道 · ","Overlays · ")+panel.title())
    layout = W.QVBoxLayout(dialog)
    tabs = W.QTabWidget()
    layout.addWidget(tabs)
    math_page = W.QWidget()
    form = W.QFormLayout(math_page)
    a,b = W.QComboBox(),W.QComboBox()
    a.addItems(main.channel_names[:main.channel_count])
    b.addItems(["0", *main.channel_names[:main.channel_count]])
    scale,offset = W.QDoubleSpinBox(),W.QDoubleSpinBox()
    unit = W.QLineEdit()
    unit.setMaxLength(12)
    for spin in (scale,offset):
        spin.setDecimals(6)
        spin.setRange(-1e6,1e6)
    scale.setValue(1)
    for name,widget in zip(("A","B",tr("系数","Scale"),tr("偏移","Offset"),tr("单位","Unit")),(a,b,scale,offset,unit)):
        form.addRow(name,widget)
    tabs.addTab(math_page,tr("计算通道","Math"))
    options = [lambda: dict(kind="math",a=a.currentIndex(),b=b.currentIndex()-1,
                            scale=scale.value(),offset=offset.value(),unit=unit.text())]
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
    hint = W.QLabel(tr("计算式 (A − B) × 系数 + 偏移。电机参数取自 INFINICAN，添加后独立保存。",
                       "Formula (A − B) × scale + offset. Motor parameters are copied from INFINICAN."))
    hint.setWordWrap(True)
    layout.addWidget(hint)
    specs = list(panel.sources)
    items = W.QListWidget()
    items.addItems([label(s) for s in specs])
    layout.addWidget(items)
    row = W.QHBoxLayout()
    layout.addLayout(row)

    def append():
        try:
            spec = normalized(options[tabs.currentIndex()]())
            if spec not in specs and len(specs)<12:
                specs.append(spec)
                items.addItem(label(spec))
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
        configure(panel,specs)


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
    root.addAction(tr("电机与计算通道…","Motor and math channels…"),lambda: edit(main,panel))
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


class SourceTree(W.QTreeWidget):
    """A local drag carries a validated source spec, never serialized device handles."""
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1,W.QHeaderView.ResizeMode.ResizeToContents)
        self.setMinimumHeight(56)
        self.setMaximumHeight(210)
        self.itemCollapsed.connect(self.fit_rows)
        self.itemExpanded.connect(self.fit_rows)
        self.setIndentation(14)
        self.setDragEnabled(True)
        self.setUniformRowHeights(True)
        self.setToolTip(tr("展开后拖入波形。已绑定的电机在切换 ID 后仍可查看。",
                           "Expand to drag onto a plot. Bound motors remain available when ID changes."))
        self.rows = []
        self.signature = None
        self.setVisible(False)

    def fit_rows(self,*args):
        rows = self.topLevelItemCount()
        for i in range(self.topLevelItemCount()):
            group = self.topLevelItem(i)
            if group.isExpanded():
                rows += group.childCount()
        self.setMaximumHeight(max(56,min(210,rows*(self.fontMetrics().height()+6)+10)))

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
            expanded = {self.topLevelItem(i).text(0) for i in range(self.topLevelItemCount())
                        if self.topLevelItem(i).isExpanded()}
            self.clear()
            self.rows.clear()
            self.signature = signature
            self.setVisible(bool(active))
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
            self.fit_rows()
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
