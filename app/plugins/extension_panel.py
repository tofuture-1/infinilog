import json
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets
from app.ui.localization import tr
from app.plugins.extension_store import online_catalog, SOURCES, version, verify, validate


def skin_info(key):
    return {
        "studio": (tr("工作台", "Studio"), tr("深蓝底与蓝色强调，适合日常波形调试。", "Navy surfaces and blue highlights for everyday debugging.")),
        "jade": (tr("青玉", "Jade"), tr("低亮度青绿色，突出通道和选中状态。", "Dark teal with distinct selections.")),
        "graphite": (tr("石墨", "Graphite"), tr("中性灰底，减少多彩曲线周围的色彩干扰。", "Neutral graphite for multicolor plots.")),
        "iris": (tr("鸢尾", "Iris"), tr("深紫背景与淡紫色强调。", "Violet surfaces with lilac highlights.")),
        "daylight": (tr("晨光", "Daylight"), tr("浅色背景，适合明亮环境和投影。", "Light surfaces for bright rooms.")),
        "classic": (tr("经典", "Classic"), tr("保留旧版暗色控件与布局细节。", "Original dark controls.")),
        "ext-midnight": (tr("午夜", "Midnight"), tr("深蓝背景、柔蓝选中色和 8 像素圆角，控件内边距 5 像素。", "Soft blue accents, 8 px radius and 5 px padding.")),
        "ext-lagoon": (tr("潟湖 Lagoon", "Lagoon"), tr("蓝绿色紧凑主题，3 像素圆角、2 像素内边距，适合小屏多窗口。", "Compact teal theme with 3 px radius and 2 px padding.")),
    }.get(key, (key.removeprefix("user-").removeprefix("ext-"), tr("自定义配色", "Custom palette")))


def info(item):
    if item["id"].startswith("@"):
        return skin_info(item["id"][1:])
    if item["id"] == "speed-dial":
        return tr("转速表", "Speed dial"), tr("单通道指针仪表，量程 −6000 至 6000 rpm。", "Single-channel dial, −6000 to 6000 rpm.")
    if item["id"] == "level-meter":
        return tr("电平条", "Level meter"), tr("以分段条显示 0 至 100% 的通道值。", "Segmented level from 0 to 100%.")
    if item["kind"] == "component" and not item["id"].startswith(":"):
        return item["name"], item["description"]
    if item["id"] == "dm-feedback":
        return tr("达妙电机反馈", "DM Feedback"), tr("解析标准帧 ID 0 的 8 字节载荷，显示电机编号、状态、位置、速度、力矩原码和温度。", "Decode standard ID 0 motor status, position, speed, torque and temperatures.")
    if item["id"] in ("midnight", "lagoon"):
        return skin_info("ext-" + item["id"])
    return item["name"], item["description"]


class ExtensionPanel(QtWidgets.QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.store = main.extensions
        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(8, 8, 8, 8)
        col.setSpacing(6)
        row = QtWidgets.QHBoxLayout()
        col.addLayout(row)
        heading = QtWidgets.QLabel(tr("插件", "Plugins"))
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        row.addWidget(heading)
        row.addStretch()
        def button(layout, title, fn):
            btn = QtWidgets.QPushButton(title)
            btn.clicked.connect(fn)
            layout.addWidget(btn)
            return btn
        button(row, tr("检查更新", "Check"), self.check)
        button(row, tr("本地安装", "Local"), self.local)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(tr("搜索插件名称或用途", "Search plugins"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        col.addWidget(self.search)
        filters = QtWidgets.QHBoxLayout()
        filters.setSpacing(5)
        col.addLayout(filters)
        self.category = QtWidgets.QComboBox()
        self.status = QtWidgets.QComboBox()
        for caption, key in [(tr("全部类型", "All types"), ""), (tr("主题", "Themes"), "theme"),
                             (tr("组件", "Widgets"), "component"), (tr("协议解码", "Decoders"), "decoder"), (tr("分析工具", "Analysis"), "analysis"),
                             (tr("工作台", "Workbench"), "workbench"), (tr("设备适配器", "Adapters"), "adapter")]:
            self.category.addItem(caption, key)
        for caption, key in [(tr("全部状态", "All states"), ""), (tr("已安装", "Installed"), "installed"),
                             (tr("可下载", "Available"), "online"), (tr("已启用", "Active"), "active"),
                             (tr("未启用", "Inactive"), "inactive"), (tr("可更新", "Updates"), "updates")]:
            self.status.addItem(caption, key)
        for combo in (self.category, self.status):
            combo.setMinimumWidth(30)
            combo.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
            combo.currentIndexChanged.connect(self.refresh)
            filters.addWidget(combo, 1)
        palette = QtWidgets.QHBoxLayout()
        col.addLayout(palette)
        self.import_btn = button(palette, tr("导入配色", "Import palette"), lambda: main._skin_file(True))
        self.export_btn = button(palette, tr("导出当前配色", "Export current"), lambda: main._skin_file(False))
        self.items = QtWidgets.QListWidget()
        from app.plugins.plugin_tile import configure_tiles
        configure_tiles(main, self.items)
        self.items.setMinimumHeight(176)
        self.items.itemDoubleClicked.connect(self.details)
        self.items.currentRowChanged.connect(self.describe)
        col.addWidget(self.items, 1)
        self.info = QtWidgets.QLabel()
        self.info.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        self.info.hide()
        col.addWidget(self.info)
        actions = QtWidgets.QHBoxLayout()
        col.addLayout(actions)
        self.details_btn = button(actions, tr("详情", "Details"), self.details)
        self.activate = button(actions, "", lambda: self.run("activate"))
        self.activate.setObjectName("primary")
        self.open_plugin = button(col, tr("打开组件库", "Open widgets"), self.open_current)
        self.install = button(col, "", self.download)
        self.undo = button(col, tr("回退版本", "Rollback"), lambda: self.run("rollback"))
        self.remove = button(col, tr("卸载下载版本", "Remove download"), lambda: self.run("remove"))
        self.note = QtWidgets.QLabel(" / ".join(self.store.errors))
        self.note.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        col.addWidget(self.note)
        self.refresh()

    def sources(self):
        return {"github": SOURCES[:1], "gitee": SOURCES[1:]}.get(self.main.update_source, SOURCES)

    def task(self, fn, done):
        if self.main.update_task:
            self.note.setText(tr("请等待当前下载结束", "Wait for the current download"))
            return
        self.main._run_update_task(fn, done, tr("正在读取插件…", "Loading plugins…"),
                                   plugin=True, detail=self.main.update_source)

    def check(self):
        sources = self.sources()
        def done(items):
            self.store.available.update(items)
            self.refresh()
            self.note.setText(tr("已刷新官方目录", "Catalogue refreshed"))
        self.task(lambda: online_catalog(sources), done)

    def select(self, key):
        for row in range(self.items.count()):
            if self.items.item(row).data(QtCore.Qt.ItemDataRole.UserRole) == key:
                self.items.setCurrentRow(row)
                self.items.scrollToItem(self.items.item(row))
                break

    def refresh(self, *_):
        key = self.key()
        self.local_skins = {"@" + k: dict(id="@"+k, kind="theme", name=k, version="",
                                          description=skin_info(k)[1])
                            for k in self.main.skins if not k.startswith("ext-")}
        self.installed = {**self.store.installed, **self.local_skins, **self.main.components.builtins}
        for btn in (self.import_btn, self.export_btn):
            btn.setVisible(self.category.currentData() == "theme")
        self.items.clear()
        entries = {**self.store.available, **self.installed}
        for k, item in sorted(entries.items(), key=lambda pair: not self.main.extension_active(pair[0])):
            kind = {"theme": tr("主题", "Theme"), "component": tr("组件", "Widget"),
                    "workbench": tr("工作台", "Workbench"), "adapter": tr("适配器", "Adapter"),
                    "analysis": tr("分析", "Analysis"), "decoder": tr("协议", "Decoder")}[item["kind"]]
            category = self.category.currentData()
            if category and category != item["kind"]:
                continue
            title, desc = info(item)
            if self.search.text().casefold() not in (kind+k+item["name"]+title+desc).casefold():
                continue
            active = self.main.extension_active(k)
            installed = k in self.installed
            update = installed and k in self.store.available and version(self.store.available[k]["version"]) > version(item["version"])
            if not {"": True, "installed": installed, "online": not installed, "active": active,
                    "inactive": installed and not active, "updates": update}[self.status.currentData()]:
                continue
            state = tr("已启用", "Active") if active else tr("已安装", "Installed") if installed else tr("可下载", "Available")
            if update:
                state = tr("可更新", "Update")
            elif k in self.local_skins and not active:
                state = tr("已导入", "Imported") if k.startswith("@user-") else tr("内置", "Built in")
            line = QtWidgets.QListWidgetItem(title)
            line.setToolTip(desc)
            line.setData(256, k)
            line.setData(257, "  ·  ".join(filter(None, (kind, state, item["version"]))))
            line.setData(258, item["kind"])
            if item["kind"] == "theme" and installed:
                line.setData(259, list(self.main.skins[k[1:] if k in self.local_skins else "ext-" + k][:3]))
            self.items.addItem(line)
            if k == key:
                self.items.setCurrentItem(line)
        if self.items.currentRow() < 0:
            self.items.setCurrentRow(0)
        self.describe()

    def key(self):
        item = self.items.currentItem()
        return item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None

    def describe(self, *_):
        key = self.key()
        current = self.installed.get(key)
        new = self.store.available.get(key)
        item = current or new
        self.details_btn.setVisible(bool(item))
        self.info.setText(tr("没有匹配项", "No matches"))
        self.info.setVisible(not item)
        self.open_plugin.setVisible(bool(current and current["kind"] == "component" and self.main.extension_active(key)))
        self.activate.setVisible(bool(current))
        self.activate.setText(tr("停用", "Disable") if self.main.extension_active(key) else tr("启用", "Enable"))
        self.activate.setEnabled(True)
        if current and current["kind"] == "theme":
            active = self.main.extension_active(key)
            self.activate.setText(tr("当前主题", "Current theme") if active else tr("应用主题", "Apply theme"))
            self.activate.setEnabled(not active)
        self.install.setVisible(bool(new and (not current or version(new["version"]) > version(current["version"]))))
        caption = tr("更新至 ", "Update to ") if current else tr("下载安装 ", "Install ")
        self.install.setText(caption + (new["version"] if new else ""))
        self.install.setObjectName("primary")
        self.undo.setVisible(bool(current and key in self.store.installed and (self.store.root / key / "previous.json").is_file()))
        self.remove.setVisible(bool(current and key in self.store.installed and current != self.store.builtin.get(key)))

    def open_current(self):
        self.main.workbench_tabs.setCurrentIndex(0)
        self.main.components_btn.click()

    def details(self, *_):
        key = self.key()
        item = self.installed.get(key) or self.store.available.get(key)
        if not item:
            return
        title, body = info(item)
        dialog = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(dialog)
        heading = QtWidgets.QLabel()
        heading.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        heading.setText(f"{title}  {item['version']}")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        col.addWidget(heading)
        if item["kind"] == "theme":
            data = self.main.extension_themes.get(key)
            if key in self.local_skins:
                data = dict(zip(("accent","surface","edge","plot"),self.main.skins[key[1:]]))
            if data:
                row = QtWidgets.QHBoxLayout()
                for name in ("surface", "edge", "accent", "plot"):
                    color = QtWidgets.QLabel()
                    color.setFixedHeight(40)
                    color.setStyleSheet(f"background:{data[name]};border-radius:5px")
                    color.setToolTip(data[name])
                    row.addWidget(color)
                col.addLayout(row)
            steps = tr("点击「应用主题」后全局生效。选择其他主题即可切换。", "Apply globally. Select another theme here to switch.")
            rights = tr("只修改配色与控件样式，不访问设备。", "Style only. No device access.")
        elif item["kind"] == "workbench":
            steps = tr("从顶栏选择 INFINICAN。左侧连接页管理设备，帧列表按接收顺序查看明细。「按 ID 统计」每组只保留一行，双击可回到对应的时间流。需要其他页面时可独立启用负载或数据插件。",
                       "Select INFINICAN in the title bar. Connection options appear on the left. Frames shows events in order. By ID groups them into rows. Double-click a row for the timeline. Additional pages come from plugins.")
            rights = tr("与串口独立，切换页面不停止采集。设备访问由适配器提供。", "Independent from serial. Switching views keeps capture running. Adapters provide device access.")
        elif item["kind"] == "adapter":
            steps = tr("启用工作台和达妙适配器后，打开 INFINICAN，选择设备并开始分析。停用前须停止采集。", "Enable both plugins, open INFINICAN and choose a device. Stop capture before disabling.")
            rights = tr("独立收帧，手动确认后可发送单帧。停用工作台会暂停其所有子插件。", "Receives frames and supports manually confirmed single sends. Disabling the workbench suspends its plugins.")
        elif key in (":motor-dm", ":motor-dji"):
            page = tr("达妙电机", "DM motor") if key == ":motor-dm" else tr("DJI 电机", "DJI motor")
            steps = tr("在插件中启用 CAN 工作台，进入 INFINICAN → 数据解析 → {}。选择读数卡片后，点击「加入波形」选择工作区图卡。在 INFINILOG 中缩放、对比或查看历史。「趋势 CSV」单独导出本页缓存。",
                       "Enable the CAN workbench and open INFINICAN → Data views → {}. Select a reading and use Add to plot to compare it in INFINILOG. Trend CSV exports this page’s cached readings.").format(page)
            rights = tr("使用工作台已有数据。切换页面不会自动发送指令，导出文件由你指定保存位置。",
                        "Uses workbench data. Switching pages sends no commands. You choose the export destination.")
            if key == ":motor-dm":
                steps += tr(" 在中央选择参数行，在右栏逐项读取。核实反馈地址与 ID 后，读取 PMAX、VMAX、TMAX 可更新本地量程。使能前先核对 CTRL_MODE。", " Select a row and read it from the right pane. Verify ID and RX. Read PMAX, VMAX and TMAX for local scaling. Check CTRL_MODE before enabling.")
                rights = tr("读取参数和 MIT 使能、失能均会发送报文，每次需要手动确认。", "Register reads and MIT enable/disable require manual send confirmation.")
            else:
                steps += tr(" 先核对型号、ID 和减速比。手动检查记录角度变化和峰值转速。点动仅限隔离的单台空载电机。", " Verify the model, ID and ratio. The manual check tracks angle change and peak speed. Pulses are for one isolated unloaded motor only.")
                rights = tr("手动转动检查只读。单次点动写入整个指令组并请求归零，不能作为紧急停止。", "Manual checks are read-only. A pulse writes the entire group and requests zero. It is not an emergency stop.")
        elif item["kind"] == "analysis":
            steps = tr("在 INFINICAN → 总线统计 → 总线负载查看最近 60 秒的估算占用率，用于区分短时峰值和持续高负载。停用后释放图表资源，再次启用从当前时间开始。", "INFINICAN → Statistics → Bus load shows estimated utilization over 60 seconds. Compare short peaks with sustained traffic. Re-enabling starts fresh.")
            rights = tr("只读总线统计，不访问设备。", "Read-only statistics.")
        elif item["kind"] == "component":
            steps = tr("启用后打开左侧「组件」，双击图卡添加或拖至波形边缘分屏。通过图卡的 ⋯ 绑定通道。停用后布局保留，再次启用即可恢复。", "Enable, then add from Widgets and bind channels via ⋯. Disabling retains the layout.")
            rights = (tr("发送前须手动启用控制，重新启用插件不会恢复发送授权。", "Sending needs manual arming after reactivation.")
                      if key == ":controls" else tr("只读通道，不发送指令。", "Read-only channel access."))
        else:
            steps = tr("启用后打开 INFINICAN → 总线统计 → 按 ID 统计，选择匹配帧。请核对设备 ID、帧布局和量程。停用可恢复原始数据。", "Open CAN → Statistics → ID summary and check ID, layout and scaling. Disable for raw data.")
            rights = tr("只读解析接收帧，不向设备发送指令。", "Decodes received frames only.")
        detail = QtWidgets.QTextBrowser()
        from html import escape
        sections = [(tr("使用方法", "Usage"), steps), (tr("权限范围", "Permissions"), rights)]
        if key.startswith(":"):
            contract = tr("随应用分发的内置模块，接口由主程序维护。不能用本地 .ilog 安装同等权限的代码。", "Bundled module maintained by the host. A local .ilog cannot install executable modules.")
        elif key.startswith("@"):
            contract = tr("本地配色文件，使用主题导入导出，不含可执行代码。", "Local colors imported as theme data. No executable code.")
        else:
            contract = tr("数据插件 API 1 · 类型 {}。安装时校验版本、字段和 SHA-256。参见使用说明中的插件格式。", "Data plugin API 1 · {}. Version, fields and SHA-256 are verified. See the manual for the package format.").format(item["kind"])
        if item["kind"] == "component" and not key.startswith(":"):
            if key in self.store.installed:
                try:
                    meter = verify(item, self.store.payload(item))
                except (OSError, ValueError, RecursionError):
                    summary = tr("本地文件校验失败，请重新安装。", "Local verification failed. Reinstall this meter.")
                else:
                    shape = tr("条形", "Bar") if meter["style"] == "bar" else tr("圆弧", "Arc")
                    color = meter.get("color", tr("跟随主题", "Theme accent"))
                    summary = tr("{} · 范围 {} 至 {} {} · 保留 {} 位小数 · {}",
                                 "{} · Range {} to {} {} · {} decimal places · {}").format(
                        shape, meter["min"], meter["max"], meter["unit"], meter["precision"], color)
                sections.insert(0, (tr("仪表参数", "Meter parameters"), summary))
            contract += tr(" 仪表绑定一个数值通道。style 可选 bar 或 arc，min 和 max 定义量程，precision 为 0–6，unit 是单位，color 可选 #RRGGBB。示例见 examples/build_meter.py。",
                           " Bind one numeric channel. Use bar or arc for style, min and max for the range, precision from 0 to 6, unit for units and optional #RRGGBB color. See examples/build_meter.py.")
        elif item["kind"] == "theme" and not key.startswith("@"):
            contract += tr(" accent、surface、edge、plot 分别控制强调色、面板、边框与绘图区。可选 radius 为 0–14，padding 为 0–8。",
                           " Set accent, surface, edge and plot colors. Optional radius ranges from 0 to 14 and padding from 0 to 8.")
        sections.append((tr("插件接口", "Plugin interface"), contract))
        detail.setHtml("<p>" + escape(body) + "</p>" + "".join(
            f"<h3>{escape(name)}</h3><p>{escape(text)}</p>" for name, text in sections
        ) + f"<hr><p>ID　{escape(key.lstrip(':'))}</p>")
        detail.document().setDocumentMargin(16)
        col.addWidget(detail)
        close = QtWidgets.QPushButton(tr("关闭", "Close"))
        close.clicked.connect(self.main._close_plugin_details)
        col.addWidget(close)
        self.main._open_plugin_details(dialog)

    def run(self, action, item=None, data=None):
        try:
            key = item["id"] if item else self.key()
            active = self.main.extension_active(key)
            if action == "activate":
                if key in self.local_skins:
                    self.main.select_skin(key[1:])
                else:
                    self.main.enable_extension(key, not active)
            else:
                kind = (item or self.installed[key])["kind"]
                if action == "install":
                    self.store.install(item, data)
                elif action == "rollback":
                    self.store.rollback(key)
                else:
                    self.store.remove(key)
                if kind == "component":
                    self.main.components.change(self.main, key, active and action != "remove")
                elif active and action == "remove":
                    self.main.enable_extension(key, False)
                self.main.load_extension_themes()
                if kind != "component" and active and action != "remove":
                    self.main.enable_extension(key, True)
            self.note.clear()
            if action == "install":
                self.status.setCurrentIndex(0)
                self.category.setCurrentIndex(self.category.findData(kind))
                self.search.clear()
            self.refresh()
            self.select(key)
        except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
            self.note.setText(str(exc))

    def download(self):
        item = self.store.available[self.key()]
        sources = self.sources()
        self.task(lambda: self.store.download(item, sources), lambda data: self.run("install", item, data))

    def local(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "INFINILOG", "", "*.ilog")
        if path:
            try:
                with Path(path).open("rb") as f:
                    blob = f.read(131073)
                if len(blob) > 131072:
                    raise ValueError("Maximum 128 KiB")
                package = json.loads(blob)
                self.run("install", validate(package["manifest"]), package["data"].encode("utf8"))
            except (AttributeError, TypeError, KeyError, OSError, ValueError, RecursionError) as exc:
                self.note.setText(str(exc))
