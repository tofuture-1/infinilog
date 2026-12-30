"""CAN/CAN FD workbench for the native Windows adapter."""
from collections import deque
import csv
import os
import tempfile
from threading import Thread
from pathlib import Path
import sys
import time

from PySide6 import QtCore, QtWidgets, QtGui
from app.ui.localization import tr
from app.can.can_signals import decode, load_decoder
from app.can.dm_adapter import DmAdapter


from app.can.session import CanSession, CAPACITY, frame_seconds

FIELDS = {2: "remote", 3: "extended", 4: "bus", 5: "id", 6: "direction", 7: "length"}


def display_value(col, value):
    if col == 2:
        return tr("远程帧", "Remote") if value else tr("数据帧", "Data")
    if col == 3:
        return tr("扩展帧", "Extended") if value else tr("标准帧", "Standard")
    if col == 5:
        return f"0x{value:X}"
    if col == 6:
        if value == "anomaly":
            return tr("帧异常", "Invalid frame")
        return tr("发送", "TX") if value else tr("接收", "RX")
    return str(value)


def frame_value(row, key):
    return "anomaly" if key == "direction" and row.get("anomaly") else row[key]


def export_csv(path, labels, rows):
    temp = tempfile.NamedTemporaryFile(mode="w", dir=Path(path).parent, delete=False,
                                       encoding="utf-8-sig", newline="")
    try:
        with temp:
            writer = csv.writer(temp)
            writer.writerow(labels + ["DLC", "device_ts", "channel", "unix_s"])
            for row in rows:
                writer.writerow([row["seq"], row["time"],
                                 *(display_value(c, frame_value(row, k)) for c, k in FIELDS.items()),
                                 row["data"], row["dlc"], row["device_ts"], row["channel"],
                                 row["received_at"]])
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class FilterHeader(QtWidgets.QHeaderView):
    ink = "#cfd8dc"
    accent = "#779FDF"

    def paintSection(self, painter, rect, index):
        if index not in FIELDS:
            return super().paintSection(painter, rect, index)
        painter.save()
        opt = QtWidgets.QStyleOptionHeader()
        self.initStyleOption(opt)
        self.initStyleOptionForIndex(opt, index)
        opt.rect = rect
        label, opt.text = opt.text, ""
        self.style().drawControl(QtWidgets.QStyle.ControlElement.CE_Header, opt, painter, self)
        active = index in self.model().filters
        ink = QtGui.QColor(self.accent if active else self.ink)
        painter.setPen(ink)
        space = rect.adjusted(4,0,-18,0)
        label = painter.fontMetrics().elidedText(label, QtCore.Qt.TextElideMode.ElideRight, max(0,space.width()))
        painter.drawText(space, QtCore.Qt.AlignmentFlag.AlignCenter, label)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.translate(rect.right()-10, rect.center().y())
        painter.setPen(QtGui.QPen(ink,1.5,QtCore.Qt.PenStyle.SolidLine,QtCore.Qt.PenCapStyle.RoundCap,QtCore.Qt.PenJoinStyle.RoundJoin))
        if active:
            painter.setBrush(ink)
            painter.drawPolygon(QtGui.QPolygon([QtCore.QPoint(*xy) for xy in [(-4,-4),(4,-4),(1,0),(1,3),(-1,4),(-1,0)]]))
        else:
            painter.drawPolyline(QtGui.QPolygon([QtCore.QPoint(*xy) for xy in [(-4,-1),(0,3),(4,-1)]]))
        painter.restore()


class FrameModel(QtCore.QAbstractTableModel):
    def __init__(self,parent):
        super().__init__(parent)
        self.rows = ()
        self.filters = {}
        self.labels = [tr("序号","No."),tr("时间戳","Time"),tr("帧类型","Frame"),
                       tr("帧格式","Format"),tr("CAN类型","Bus"),"ID",tr("状态","Status"),
                       tr("数据长度","Bytes"),tr("数据内容","Payload")]

    def show_frames(self, rows):
        # Snapshots reuse immutable frame dictionaries. Only append when the
        # entire prefix survives filtering, device ordering and ring eviction.
        n = len(self.rows)
        if len(rows) >= n and rows[:n] == self.rows:
            if len(rows) > n:
                self.beginInsertRows(QtCore.QModelIndex(), n, len(rows) - 1)
                self.rows = rows
                self.endInsertRows()
            return
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self,parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self,parent=QtCore.QModelIndex()):
        return len(self.labels)

    def headerData(self,section,orientation,role):
        if role==QtCore.Qt.ItemDataRole.DisplayRole and orientation==QtCore.Qt.Orientation.Horizontal:
            if section in self.filters:
                return display_value(section, self.filters[section])
            return self.labels[section]

    def data(self,index,role):
        if not index.isValid():
            return None
        if role==QtCore.Qt.ItemDataRole.TextAlignmentRole:
            return QtCore.Qt.AlignmentFlag.AlignCenter
        if role not in (QtCore.Qt.ItemDataRole.DisplayRole,QtCore.Qt.ItemDataRole.ToolTipRole):
            return None
        row=self.rows[index.row()]
        col = index.column()
        if role == QtCore.Qt.ItemDataRole.ToolTipRole:
            return f"CH {row['channel']} · device_ts {row['device_ts']} · {row.get('anomaly', '')}"
        if col in FIELDS and col != 7:
            return display_value(col, frame_value(row, FIELDS[col]))
        return row[{0:"seq", 1:"time", 7:"length", 8:"data"}[col]]


class FrameDelegate(QtWidgets.QStyledItemDelegate):
    """Paint the read-only grid without fetching all Qt item roles per cell."""
    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        palette = option.palette
        state = QtWidgets.QStyle.StateFlag
        selected = option.state & state.State_Selected
        if selected:
            painter.fillRect(rect, palette.highlight())
        painter.setPen(palette.highlightedText().color() if selected else palette.text().color())
        text = str(index.data(QtCore.Qt.ItemDataRole.DisplayRole))
        text = option.fontMetrics.elidedText(text, QtCore.Qt.TextElideMode.ElideRight,
                                            max(0, rect.width()-6))
        painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, text)
        if option.state & state.State_HasFocus:
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.restore()


class CanPanel(QtWidgets.QWidget):
    exported = QtCore.Signal(str)

    def __init__(self, root, configured_library="", parent=None, *, adapter_factory=DmAdapter):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.root = root
        self.library = configured_library
        self.adapter_factory = adapter_factory
        self.adapter = None
        self.mounted = True
        self.set_adapter(True)
        self.dropped = 0
        self.reported_error = False
        self.nominal, self.data_rate = 1000000, 5000000
        self.rate_override = None
        self.scan = QtWidgets.QPushButton(tr("刷新设备", "Refresh devices"))
        self.scan.clicked.connect(self.discover)
        self.devices = QtWidgets.QComboBox()
        self.settings = QtWidgets.QPushButton(tr("CAN 设置", "CAN settings"))
        self.connection_box = QtWidgets.QWidget()
        side = QtWidgets.QVBoxLayout(self.connection_box)
        side.setContentsMargins(2, 2, 2, 2)
        group = QtWidgets.QGroupBox(tr("CAN 连接", "CAN connection"))
        side.addWidget(group)
        side.addStretch()
        buttons = QtWidgets.QVBoxLayout(group)
        self.devices.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.devices.setMinimumContentsLength(8)
        self.devices.setPlaceholderText(tr("选择设备", "Select device"))
        buttons.addWidget(self.devices)
        options = QtWidgets.QHBoxLayout()
        options.addWidget(self.scan)
        buttons.addLayout(options)
        self.install = QtWidgets.QPushButton(tr("安装 CAN 支持", "Install CAN support"))
        self.install.clicked.connect(lambda: self._start_helper("install"))
        self.install.setVisible(not bool(self.library_path()))
        buttons.addWidget(self.install)
        options.addWidget(self.settings)
        self.toggle = QtWidgets.QPushButton(tr("开始分析", "Start capture"))
        self.toggle.setObjectName("primary")
        self.toggle.clicked.connect(self._toggle)
        buttons.addWidget(self.toggle)
        clear = QtWidgets.QPushButton(tr("清空"))
        clear.clicked.connect(self._clear)

        self.status = QtWidgets.QLabel(tr("未连接"))
        self.status.setWordWrap(True)
        buttons.addWidget(self.status)
        self.report = QtWidgets.QPushButton(tr("总线分析快照", "Bus analysis snapshot"))
        self.report.clicked.connect(self.show_report)
        buttons.addWidget(self.report)
        self.stats = QtWidgets.QLabel()
        self.stats.setWordWrap(True)
        self.stats.setObjectName("busStats")
        self.stats.setMargin(6)
        tools = QtWidgets.QHBoxLayout()
        tools.addWidget(self.stats, 1)
        self.device_order = QtWidgets.QCheckBox(tr("设备时序", "Device order"))
        self.device_order.setToolTip(tr("帧列表和 CSV 按设备时间戳排序，序号保留接收顺序。AI 数据流不变。", "Sort table and CSV by device timestamp. Sequence numbers and AI streams retain receive order."))
        self.device_order.toggled.connect(self._order_changed)
        tools.addWidget(self.device_order)
        self.reset_filter = QtWidgets.QPushButton(tr("清除筛选", "Reset filters"))
        self.reset_filter.clicked.connect(lambda: self.set_filter(None))
        tools.addWidget(self.reset_filter)
        self.export = QtWidgets.QPushButton(tr("导出 CSV", "Export CSV"))
        menu = QtWidgets.QMenu(self.export)
        menu.addAction(tr("当前筛选", "Filtered"), lambda: self.save_csv(True))
        menu.addAction(tr("全部缓存", "All buffered"), lambda: self.save_csv(False))
        self.export.setMenu(menu)
        self.exported.connect(self.export_done)
        tools.addWidget(clear)
        tools.addWidget(self.export)
        layout.addLayout(tools)
        self.table = QtWidgets.QTableView()
        self.model = FrameModel(self.table)
        self.table.setModel(self.model)
        self.table.setItemDelegate(FrameDelegate(self.table))
        self.table.verticalHeader().hide()
        self.table.setHorizontalHeader(FilterHeader(QtCore.Qt.Orientation.Horizontal,self.table))
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(True)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.filter_menu)
        header.setMinimumSectionSize(55)
        for i,width in enumerate((55,108,78,78,86,94,78,82,148)):
            self.table.setColumnWidth(i,width)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.motor_pages = {}
        self.pages = QtWidgets.QTabWidget()
        self.pages.addTab(self.table, tr("帧列表", "Frames"))
        toolbar = QtWidgets.QWidget()
        actions = QtWidgets.QHBoxLayout(toolbar)
        actions.setContentsMargins(0, 0, 0, 0)
        self.freeze = QtWidgets.QPushButton(tr("暂停显示", "Pause view"))
        self.freeze.setCheckable(True)
        self.freeze.toggled.connect(self._freeze_table)
        actions.addWidget(self.freeze)
        latest = QtWidgets.QPushButton(tr("回到最新", "Latest"))
        latest.clicked.connect(self._latest)
        actions.addWidget(latest)
        tools.addWidget(toolbar)
        self.pages.currentChanged.connect(lambda index: toolbar.setVisible(index == 0))
        self.table.clicked.connect(self._inspect)
        from app.can.composer import FrameComposer
        self.composer = FrameComposer(self)
        self.detail = QtWidgets.QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText(tr("在报文监视中点击一行，在这里查看详情。此区域只读。",
                                          "Select a row in Frames to inspect it here. Read-only."))
        self.load_chart = None
        self.load_page = QtWidgets.QWidget()
        self.load_layout = QtWidgets.QVBoxLayout(self.load_page)
        self.load_layout.setContentsMargins(0, 0, 0, 0)
        self.pages.addTab(self.load_page, tr("总线负载 · 60 s", "Bus load · 60 s"))
        overview = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(overview)
        column.setContentsMargins(6, 6, 6, 6)
        row = QtWidgets.QHBoxLayout()
        self.decoder = []
        self.decoder_name = QtWidgets.QLabel(tr("原始数据", "Raw data"))
        self.decoder_name.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.decoder_name.setMinimumWidth(35)
        self.decoder_name.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        row.addWidget(self.decoder_name, 1)
        for caption, action in [(tr("达妙反馈示例", "DM example"), self._dm_example),
                                (tr("加载解码插件", "Load decoder"), self._load_plugin),
                                (tr("停用", "Disable"), lambda: self._set_decoder(None))]:
            button = QtWidgets.QPushButton(caption)
            button.clicked.connect(action)
            row.addWidget(button)
        column.addLayout(row)
        self.overview = QtWidgets.QTableWidget(0, 7)
        self.overview.setHorizontalHeaderLabels(["ID", tr("格式","Format"), tr("累计","Count"),
            tr("间隔 ms","Delta ms"), tr("最新序号","Seq"), tr("数据","Payload"), tr("信号","Signals")])
        self.overview.verticalHeader().hide()
        self.overview.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.overview.horizontalHeader().setStretchLastSection(True)
        self.overview.setColumnWidth(5, 220)
        self.overview.cellDoubleClicked.connect(self._focus_group)
        self.overview.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.overview.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.overview.currentCellChanged.connect(lambda *_: self._show_signals())
        self.signal_table = QtWidgets.QTableWidget(0, 3)
        self.signal_table.setHorizontalHeaderLabels([tr("解码信号","Signal"),tr("数值","Value"),tr("单位","Unit")])
        self.signal_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.signal_table.verticalHeader().hide()
        self.signal_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.signal_table.hide()
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        split.addWidget(self.overview)
        split.addWidget(self.signal_table)
        split.setSizes([240, 260])
        column.addWidget(split, 1)
        column.addWidget(QtWidgets.QLabel(tr("全总线 · 双击 ID 查看时间流 · 间隔按主机接收时间计算",
            "All IDs · Double-click to filter frames · Host receive intervals")))
        overview_index = self.pages.addTab(overview, tr("按 ID 统计", "By ID"))
        self.pages.setTabToolTip(overview_index, tr(
            "按 ID 和帧格式汇总次数、间隔与最新数据，双击一行查看时间流。",
            "Count, interval and latest data by ID and format. Double-click a row for its timeline."))
        self.session = CanSession()
        self.summary = ()
        self.pages.currentChanged.connect(lambda index: self._render_groups() if index == 2 else None)
        from app.ui.titlebar import ModeTabs
        self.subpages = ModeTabs()
        self.subpages.setDrawBase(False)
        self.subpages.setExpanding(False)
        self.subpages.setObjectName("canSubpages")
        self.subpages.hide()
        self.subpages.currentChanged.connect(self._select_subpage)
        layout.addWidget(self.subpages)
        layout.addWidget(self.pages, 1)
        self.frames = self.session.frames
        self.filtered = deque()
        self.criteria = ()
        self.opened = False
        self.load = self.session.load
        self.dirty = False
        self.ids = self.session.ids
        self.total = 0
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(250)

    def _select_subpage(self, index):
        if index >= 0:
            self.pages.setCurrentIndex(self.subpages.tabData(index))

    def set_subpages(self, members):
        tabs = self.subpages
        same_group = [tabs.tabData(i) for i in range(tabs.count())] == members
        with QtCore.QSignalBlocker(tabs):
            while not same_group and tabs.count():
                tabs.removeTab(0)
            for index, page in enumerate(members):
                title = self.pages.tabText(page).split("  ")[0]
                tab = index if same_group else tabs.addTab(title)
                if same_group and tabs.tabText(tab) != title:
                    tabs.setTabText(tab, title)
                tabs.setTabData(tab, page)
                tabs.setTabToolTip(tab, self.pages.tabToolTip(page))
                if page == self.pages.currentIndex():
                    tabs.setCurrentIndex(tab)
        tabs.setVisible(len(members) > 1)
        if not same_group:
            tabs.motion.stop()
            tabs.previous = tabs.currentIndex()
        elif tabs.previous != tabs.currentIndex():
            tabs.animate_selection(tabs.currentIndex())
        tabs.refresh_hover()
        tabs.update()
        for control in (self.device_order, self.reset_filter, self.export):
            control.setVisible(self.pages.currentIndex() == 0)

    def apply_skin(self, skin):
        accent, surface, edge, background = skin
        ink = "#253752" if QtGui.QColor(background).lightness() > 150 else "#cfd8dc"
        self.table.setStyleSheet(
            f"QTableView {{background:{background};color:{ink};gridline-color:{edge};"
            f"selection-background-color:{accent};selection-color:#101820;}}"
            f"QHeaderView::section {{background:{surface};color:{ink};padding:4px;border:1px solid {edge};}}")
        header = self.table.horizontalHeader()
        header.ink, header.accent = ink, accent
        header.viewport().update()
        self.overview.setStyleSheet(self.table.styleSheet())
        self.signal_table.setStyleSheet(self.table.styleSheet())
        self.stats.setStyleSheet(f"QLabel#busStats {{ background:{background}; color:{ink}; border-left:3px solid {accent}; border-radius:4px; }}")
        self.pages.tabBar().setDrawBase(False)
        self.pages.tabBar().setStyleSheet(
            f"QTabBar::tab {{ background:transparent; color:{ink}; padding:7px 10px; border-bottom:2px solid transparent; }}"
            f"QTabBar::tab:selected {{ background:{background}; color:{accent}; border-bottom-color:{accent}; }}")
        self.detail.setStyleSheet(f"background:{background};color:{ink};font-family:Consolas,monospace;")
        self.freeze.setStyleSheet(f"QPushButton:checked {{border:1px solid {accent};color:{accent};}}")
        self.chart_skin = (background, accent, ink)
        for page in self.motor_pages.values():
            page.apply_skin(*self.chart_skin)
        if self.load_chart is not None:
            self.load_chart.apply_skin(*self.chart_skin)

    def enable_load_chart(self, enabled):
        if enabled and self.load_chart is None:
            from app.plugins.can_load import LoadChart
            self.load_chart = LoadChart()
            self.load_layout.addWidget(self.load_chart)
            if hasattr(self, "chart_skin"):
                self.load_chart.apply_skin(*self.chart_skin)
        elif not enabled and self.load_chart is not None:
            if self.pages.currentIndex() == 1:
                self.pages.setCurrentIndex(0)
            self.load_chart.hide()
            self.load_layout.removeWidget(self.load_chart)
            self.load_chart.deleteLater()
            self.load_chart = None
        self.pages.setTabVisible(1, enabled)

    def _dm_example(self):
        import sys
        root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        self._set_decoder(root / "examples" / "dm_feedback.json")

    def _load_plugin(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "CAN JSON", "", "JSON (*.json)")
        if path:
            self._set_decoder(Path(path))

    def _set_decoder(self, path):
        try:
            self.decoder = load_decoder(path) if path else []
        except (ValueError, OSError, RecursionError) as exc:
            QtWidgets.QMessageBox.warning(self, "CAN JSON", str(exc))
            return
        self.decoder_path = path
        self.decoder_name.setText(path.name if path else tr("原始数据", "Raw data"))
        self._refresh()

    def _focus_group(self, index, column):
        item = self.overview.item(index, 0)
        if item:
            ident, extended = item.data(QtCore.Qt.ItemDataRole.UserRole)
            self.set_filter(None)
            self.set_filter(5, ident)
            self.set_filter(3, extended)
            self.pages.setCurrentIndex(0)
            self._latest()

    def _show_signals(self):
        i = self.overview.currentRow()
        signals = self.summary[i]["signals"] if 0 <= i < len(self.summary) else []
        self.signal_table.setVisible(bool(signals))
        self.signal_table.setRowCount(len(signals))
        for index, signal in enumerate(signals):
            for col, value in enumerate((signal["name"], signal["value"], signal["unit"])):
                cell = self.signal_table.item(index, col)
                if cell is None:
                    cell = QtWidgets.QTableWidgetItem()
                    cell.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    self.signal_table.setItem(index, col, cell)
                if cell.text() != str(value):
                    cell.setText(str(value))

    def _render_groups(self):
        if not self.overview.isVisible():
            return
        old = self.overview.item(self.overview.currentRow(), 0)
        selected = old.data(QtCore.Qt.ItemDataRole.UserRole) if old else None
        target = None
        self.overview.setRowCount(len(self.summary))
        for i, group in enumerate(self.summary):
            if selected == (group["id"], group["extended"]) or (selected is None and target is None and group["signals"]):
                target = i
            signals = " · ".join(f"{s['name']} {s['value']:g}{s['unit']}" for s in group["signals"])
            values = (hex(group["id"]), display_value(3, group["extended"]), group["count"],
                      group["delta_ms"], group["seq"], group["data"], signals)
            for j, value in enumerate(values):
                item = self.overview.item(i, j)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    self.overview.setItem(i, j, item)
                text = str(value) if value is not None else "—"
                if item.text() != text:
                    item.setText(text)
                    item.setToolTip(text)
                if not j:
                    item.setData(QtCore.Qt.ItemDataRole.UserRole,(group["id"], group["extended"]))

        if target is not None and self.overview.currentRow() != target:
            self.overview.setCurrentCell(target, 0)
        self._show_signals()

    def _inspect(self, index):
        if not index.isValid():
            return
        row = self.model.rows[index.row()]
        self.freeze.setChecked(True)
        payload = bytes.fromhex(row["data"])
        lines = [f'#{row["seq"]}   {row["time"]}', f'ID  0x{row["id"]:X}   {row["bus"]}',
                 f'CH {row["channel"]}   DLC {row["dlc"]}   {row["length"]} B',
                 str(display_value(6, frame_value(row, "direction"))), "EXT" if row["extended"] else "STD",
                 "RTR" if row["remote"] else "DATA", ""]
        lines.extend(f"{i:02X}   " + payload[i:i+8].hex(" ").upper() for i in range(0, len(payload), 8))
        if not row.get("anomaly"):
            lines.extend(f"{s['name']}   {s['value']:g} {s['unit']}" for s in decode(row, self.decoder))
        self.detail.setPlainText("\n".join(lines))

    def _freeze_table(self, paused):
        self.freeze.setText(tr("继续显示", "Resume view") if paused else tr("暂停显示", "Pause view"))
        if not paused:
            self.detail.clear()
            self._refresh()

    def _latest(self):
        self.freeze.setChecked(False)
        self.table.scrollToBottom()

    def filter_menu(self, col):
        if col not in FIELDS:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction(tr("全部", "All"), lambda: self.set_filter(col))
        values = {2: [False, True], 3: [False, True], 4: ["CAN", "CAN FD", "FD BRS"],
                  6: [False, True, "anomaly"]}.get(col)
        if values is None:
            values = sorted({r[FIELDS[col]] for r in self.frames})
        if len(values) > 40:
            def choose():
                value, ok = QtWidgets.QInputDialog.getItem(
                    self, "ID", "ID", [display_value(col, v) for v in values], 0, False)
                if ok:
                    self.set_filter(col, int(value, 0))
            menu.addAction(tr("选择 ID", "Choose ID"), choose)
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
            if frame_value(row, key) != value:
                return False
        return True

    def set_filter(self, col, value=None):
        self.freeze.setChecked(False)
        filters = self.model.filters
        if col is None:
            filters.clear()
        elif value is None:
            filters.pop(col, None)
        else:
            filters[col] = value
        self.model.headerDataChanged.emit(QtCore.Qt.Orientation.Horizontal, 0, len(self.model.labels)-1)
        self.criteria = tuple((FIELDS[c], v) for c, v in filters.items())
        self.filtered.clear()
        if filters:
            self.filtered.extend(r for r in self.frames if self.matches(r))
        self.dirty = True
        self._refresh()
        self.table.scrollToBottom()

    def _order_changed(self):
        self.dirty = True
        self._refresh()

    @staticmethod
    def _ordered(rows, enabled):
        if not enabled:
            return rows
        from operator import itemgetter
        return tuple(sorted(rows, key=itemgetter("device_ts")))

    def save_csv(self, filtered):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "CAN CSV", "CAN.csv", "CSV (*.csv)")
        if not path:
            return
        rows = tuple(self.filtered if filtered and self.criteria else self.frames)
        ordered = self.device_order.isChecked()
        labels = list(self.model.labels)
        self.export.setEnabled(False)

        def write():
            try:
                export_csv(path, labels, self._ordered(rows, ordered))
                result = tr("已导出 {} 帧", "Exported {} frames").format(len(rows))
            except Exception as exc:
                result = str(exc)
            self.exported.emit(result)
        Thread(target=write, daemon=False).start()

    def export_done(self, message):
        self.export.setEnabled(True)
        self.status.setText(message)

    @property
    def operation(self):
        return self.adapter.operation if self.adapter else ""

    def set_adapter(self, enabled):
        if enabled == (self.adapter is not None):
            return
        if self.operation:
            raise ValueError(tr("请先停止 CAN 采集或等待设备操作结束", "Stop CAN capture or wait for the device operation"))
        if enabled:
            self.adapter = self.adapter_factory(self.root, self.library, self)
            self.adapter.message.connect(self._handle_message)
            self.adapter.finished.connect(self._finished)
        else:
            self.adapter.message.disconnect(self._handle_message)
            self.adapter.finished.disconnect(self._finished)
            self.adapter.deleteLater()
            self.adapter = None
        if hasattr(self, "devices"):
            self.devices.clear()
            for widget in (self.scan, self.toggle, self.devices):
                widget.setEnabled(enabled)
            self.install.setVisible(enabled and not self.library_path())
            self.status.setText(tr("未连接") if enabled else tr("请在插件中启用达妙适配器", "Enable DM adapter in Plugins"))

    def library_path(self):
        return self.adapter.library_path() if self.adapter else ""

    def _start_helper(self, operation, *args):
        if not self.mounted or not self.adapter or self.operation:
            return
        self.reported_error = False
        if not self.adapter.start(operation, *args):
            self.status.setText(tr("请先安装 CAN 支持", "Install CAN support first"))
            return
        self.scan.setEnabled(False)
        self.install.setEnabled(False)
        self.devices.setEnabled(False)
        self.toggle.setEnabled(operation == "capture")
        if operation == "capture":
            self.toggle.setText(tr("停止分析", "Stop capture"))
        self.status.setText(tr("正在开启", "Opening"))

    def discover(self):
        self._start_helper("list")

    def _toggle(self):
        if not self.mounted or not self.adapter:
            return
        if self.operation:
            self.stop()
        elif self.devices.currentData() is None:
            self.discover()
        else:
            if not self.library_path():
                self.discover()
                return
            self._clear()
            self.dropped = 0
            self._start_helper("capture", self.devices.currentData(), *(self.rate_override or ()))

    def _handle_message(self, message):
        if "tx" in message:
            self.composer.finish(message["tx"], message["ok"], message.get("zero"))
        elif "error" in message:
            self.reported_error = True
            self.status.setText(message["error"])
        elif "devices" in message:
            count = message["devices"]
            current = self.devices.currentData()
            self.devices.clear()
            for index in range(count):
                self.devices.addItem(f"{self.adapter.label} · {index + 1}", index)
            if current is not None and current < count:
                self.devices.setCurrentIndex(current)
            elif count == 1:
                # A placeholder keeps Qt at -1 even after inserting the only option.
                self.devices.setCurrentIndex(0)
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
        if self.adapter:
            self.adapter.stop()

    def _finished(self, operation, code, stopping, details):
        self.opened = False
        if operation == "capture":
            dji = self.motor_pages.get(":motor-dji")
            if dji is not None:
                dji.reset_jog()
            dm = self.motor_pages.get(":motor-dm")
            if dm is not None:
                dm.request = None
                dm.mode_at = 0
                dm.notice.setText(tr("连接已结束，回读值为历史值。", "Disconnected. Readbacks are historical."))
        self.devices.setEnabled(True)
        self.scan.setEnabled(True)
        self.install.setEnabled(True)
        self.toggle.setEnabled(True)
        self.toggle.setText(tr("开始分析", "Start capture"))
        if operation == "install" and code == 0 and not stopping:
            self.install.hide()
            QtCore.QTimer.singleShot(0, self.discover)
            return
        if self.reported_error:
            return
        if code == 0 and (stopping or operation == "capture"):
            self.status.setText(tr("未连接"))
        elif code and not self.reported_error:
            self.status.setText(tr("CAN 运行库异常退出 ({})", "CAN runtime exited unexpectedly ({})").format(code)
                                + (f" · {details[-300:]}" if details else ""))

    def _clear(self):
        self.freeze.setChecked(False)
        self.session.clear(self.opened)
        self.detail.clear()
        dm = self.motor_pages.get(":motor-dm")
        if dm is not None:
            dm.configure()
        for page in self.motor_pages.values():
            page.reset()
        self.filtered.clear()
        # Hidden tabs skip refresh. Release their retained snapshot on clear.
        self.model.show_frames(())
        self.pages.setTabText(0, tr("帧列表", "Frames") + "  0 / 0")
        if self.load_chart is not None:
            self.load_chart.reset_samples()
        self.summary = ()
        self.dirty = True

    def add_frame(self, row):
        dm = self.motor_pages.get(":motor-dm")
        if dm is not None and dm.request:
            from app.plugins.motor_sidebar import receive
            receive(dm, row)
        row = self.session.append(row, self.nominal, self.data_rate)
        if self.criteria:
            if self.filtered and self.filtered[0]["seq"] < self.frames[0]["seq"]:
                self.filtered.popleft()
            if self.matches(row):
                self.filtered.append(row)
        self.dirty = True

    @property
    def total(self):
        return self.session.total

    @total.setter
    def total(self, value):
        self.session.total = value

    @property
    def snapshot(self):
        return self.session.snapshot

    def _refresh(self):
        self.session._trim_load(time.monotonic())
        busy = sum(duration for _, duration in self.load)
        # Publish immutable snapshots to HTTP readers, even when the serial tab is active.
        status = dict(connected=self.opened,total=self.total,dropped=self.dropped,
                      device=self.devices.currentText(),fps=len(self.load),load=busy,
                      nominal_bps=self.nominal,data_bps=self.data_rate)
        if self.load_chart is not None:
            self.load_chart.sample(time.monotonic(), busy, self.opened)
        status["decoder"] = self.decoder_name.text() if self.decoder else None
        profiles = []
        for page in self.motor_pages.values():
            info = dict(model=page.model.currentText(), motor_id=page.motor.value(),
                        rx_id=page.address.value(), origin="user_configuration")
            if page.dm:
                info["display_ranges"] = [f.value() for f in page.limits]
                info["registers"] = {page.registers.item(i, 1).text(): page.registers.item(i, 2).text()
                                     for i in range(page.registers.rowCount()) if page.registers.item(i, 2)}
            else:
                info.update(ratio=page.ratio.value(), reverse=page.reverse.isChecked())
            profiles.append(info)
        status["profiles"] = profiles
        self.summary = self.session.publish(status, self.decoder)
        self._render_groups()
        if not self.isVisible():
            return
        self.stats.setText(tr("总帧 {} · ID {} · {} 帧/秒 · 估算负载 {:.3%}",
                              "Frames {} · IDs {} · {} fps · Estimated load {:.3%}").format(
                                  self.total, len(self.ids), len(self.load), busy)
                           + (tr(" · 有效 {} · 异常 {}", " · Valid {} · Anomalies {}").format(
                               self.total - self.session.anomalies, self.session.anomalies) if self.session.anomalies else "")
                           + (f" · {tr('丢帧', 'Dropped')} {self.dropped}"
                              if self.dropped else ""))
        # Hidden tabs still publish frames, but have no rows to repaint.
        if self.pages.currentIndex() != 0 or self.freeze.isChecked() or not self.dirty:
            return
        self.dirty = False
        bar = self.table.verticalScrollBar()
        follow = bar.value() >= bar.maximum()-1
        first = self.table.rowAt(0)
        anchor = self.model.rows[first]["seq"] if first >= 0 and self.model.rows else None
        rows = tuple(self.filtered) if self.criteria else self.snapshot[1]
        self.model.show_frames(self._ordered(rows, self.device_order.isChecked()))
        self.pages.setTabText(0, tr("帧列表", "Frames") + f"  {len(self.model.rows):,} / {len(self.frames):,}")
        if follow:
            self.table.scrollToBottom()
        elif anchor and self.model.rows and self.device_order.isChecked():
            bar.setValue(next((i for i, row in enumerate(self.model.rows) if row["seq"] == anchor), 0))
        elif anchor and self.model.rows:
            from bisect import bisect_left
            bar.setValue(bisect_left(self.model.rows, anchor, key=lambda r: r["seq"]))

    def show_report(self):
        self._refresh()
        result = self.read_can("/can/analysis", {})
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(tr("总线分析 · 只读快照", "Bus analysis · read-only"))
        dialog.resize(740, 460)
        layout = QtWidgets.QVBoxLayout(dialog)
        flags = {
            "silent_after_periodic_rx": tr("周期信号静默", "Silent after periodic RX"),
            "time_reversal": tr("时间倒序", "Reversed time"),
            "arrival_gap": tr("间隔突增", "Arrival gap"),
            "variable_length": tr("长度变化", "Variable length"),
            "high_estimated_load": tr("估算负载较高", "High estimated load"),
            "adapter_queue_drops": tr("接收队列有丢弃", "Receive queue drops"),
            "offline_snapshot": tr("已离线，显示历史", "Offline history"),
            "invalid_frames": tr("存在异常帧", "Invalid frames"),
            "no_recent_frames": tr("超过 1 秒无新帧", "No new frame for over 1 s"),
            "no_valid_rx_in_window": tr("窗口内无接收数据帧", "No RX data frames"),
        }
        layout.addWidget(QtWidgets.QLabel(self.stats.text()))
        status = tr("最近 {} 帧，最多显示 64 个接收 ID", "Latest {} frames, up to 64 RX IDs").format(result["window"])
        layout.addWidget(QtWidgets.QLabel(" · ".join([status]+[flags[k] for k in result["warnings"]])))
        table = QtWidgets.QTableWidget(len(result["groups"]), 6)
        table.setHorizontalHeaderLabels(["ID", tr("样本", "Count"), tr("中位 ms","Median ms"),
                                         tr("最长 ms","Max ms"), tr("距今 ms","Age ms"), tr("观察","Observations")])
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setStretchLastSection(True)
        for i, group in enumerate(result["groups"]):
            values = [("EXT " if group["extended"] else "") + f'0x{group["id"]:X}', group["count"],
                      group["median_ms"], group["max_ms"], group["age_ms"],
                      " · ".join(flags[k] for k in group["flags"]) or "—"]
            for j, value in enumerate(values):
                cell = QtWidgets.QTableWidgetItem("—" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value))
                cell.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                table.setItem(i, j, cell)
        layout.addWidget(table)
        if result["findings"]:
            reasons = {
                "shared_configured_rx": tr("多个配置共用 RX，核实来源", "Shared configured RX, verify mapping"),
                "format_or_id_mismatch": tr("有同 ID 报文，请核对格式和电机编号", "Check format and motor number"),
                "rx_not_in_window": tr("近期未见此 RX，核对反馈 ID 和缓存范围", "No RX in window, check ID and history"),
                "stale_feedback": tr("反馈超过 1 秒未更新", "Feedback older than 1 s"),
                "unexpected_status": tr("状态码异常，核对协议", "Unexpected status, check protocol"),
                "range_mismatch": tr("本地量程与回读不符", "Local range mismatch"),
                "dm_status": tr("反馈状态", "Reported status"),
            }
            from app.plugins.motor_protocol import FAULTS
            findings = QtWidgets.QPlainTextEdit()
            findings.setReadOnly(True)
            findings.setMaximumHeight(130)
            for item in result["findings"]:
                ev = item["evidence"]
                detail = ""
                if item["code"] == "dm_status":
                    detail = tr(*FAULTS.get(ev["status"], ("未知", "Unknown"))) + f' (0x{ev["status"]:X})'
                if item["code"] == "range_mismatch":
                    detail = f'{ev["register"]} {ev["display"]} / {ev["readback"]}'
                seq = f'#{item["seq"]}' if item["seq"] else ""
                findings.appendPlainText(f'{item["model"]} · ID {item["motor_id"]} · RX 0x{item["rx_id"]:X} {seq}  '
                                         f'{reasons[item["code"]]} {detail}')
            layout.addWidget(findings)
        note = QtWidgets.QLabel(tr("按主机接收时间统计。间隔异常或长度变化不能单独证明 ID 冲突或丢帧。AI 可读取 /can/analysis。",
                                  "Host arrival timing alone cannot prove ID conflicts or losses. AI endpoint: /can/analysis."))
        note.setWordWrap(True)
        layout.addWidget(note)
        dialog.exec()
        dialog.deleteLater()

    def read_can(self, path, query):
        return dict(self.session.read_can(path, query), enabled=self.mounted,
                    adapter_enabled=self.adapter is not None)
