import json
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets
from localization import tr
from extension_store import online_catalog, SOURCES, version, verify, validate


class ExtensionPanel(QtWidgets.QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.store = main.extensions
        col = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel(tr("扩展", "Extensions"))
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        col.addWidget(heading)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(tr("搜索名称或类型", "Search name or type"))
        self.search.textChanged.connect(self.refresh)
        col.addWidget(self.search)
        row = QtWidgets.QHBoxLayout()
        col.addLayout(row)
        def button(layout, title, fn):
            btn = QtWidgets.QPushButton(title)
            btn.clicked.connect(fn)
            layout.addWidget(btn)
            return btn
        button(row, tr("检查扩展更新", "Check online"), self.check)
        button(row, tr("本地安装", "Install file"), self.local)
        self.items = QtWidgets.QListWidget()
        self.items.setMinimumHeight(128)
        self.items.currentRowChanged.connect(self.describe)
        col.addWidget(self.items)
        self.info = QtWidgets.QLabel()
        self.info.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        col.addWidget(self.info)
        self.activate = button(col, "", lambda: self.run("activate"))
        self.activate.setObjectName("primary")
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
        self.main._run_update_task(fn, done, tr("正在读取扩展…", "Loading extensions…"),
                                   plugin=True, detail=self.main.update_source)

    def check(self):
        sources = self.sources()
        def done(items):
            self.store.available.update(items)
            self.refresh()
            self.note.setText(tr("已刷新官方目录", "Catalogue refreshed"))
        self.task(lambda: online_catalog(sources), done)

    def refresh(self, *_):
        key = self.key()
        self.items.clear()
        for k, item in {**self.store.available, **self.store.installed}.items():
            kind = tr("主题", "Theme") if item["kind"] == "theme" else tr("解码", "Decoder")
            if self.search.text().casefold() not in (kind + k + item["name"]).casefold():
                continue
            active = self.main.extension_active(k)
            state = tr("启用中", "Active") if active else tr("已安装", "Installed") if k in self.store.installed else tr("在线", "Online")
            line = QtWidgets.QListWidgetItem(f"{item['name']}   {item['version']}\n{kind}  ·  {state}")
            line.setData(QtCore.Qt.ItemDataRole.UserRole, k)
            if item["kind"] == "theme" and k in self.store.installed:
                tile = QtGui.QPixmap(18, 18)
                tile.fill(QtGui.QColor(self.main.extension_themes[k]["accent"]))
                line.setIcon(QtGui.QIcon(tile))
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
        current = self.store.installed.get(key)
        new = self.store.available.get(key)
        item = current or new
        self.info.setText(item["description"] if item else "")
        self.activate.setVisible(bool(current))
        self.activate.setText(tr("停用", "Disable") if self.main.extension_active(key) else tr("启用", "Enable"))
        self.install.setVisible(bool(new and (not current or version(new["version"]) > version(current["version"]))))
        self.install.setText(tr("安装 / 升级 ", "Install / update ") + (new["version"] if new else ""))
        self.undo.setVisible(bool(current and (self.store.root / key / "previous.json").is_file()))
        self.remove.setVisible(bool(current and current != self.store.builtin.get(key)))

    def run(self, action, item=None, data=None):
        try:
            key = item["id"] if item else self.key()
            active = self.main.extension_active(key)
            if action == "activate":
                self.main.enable_extension(key, not active)
            else:
                if action == "install":
                    self.store.install(item, data)
                elif action == "rollback":
                    self.store.rollback(key)
                else:
                    self.store.remove(key)
                if active and action == "remove":
                    self.main.enable_extension(key, False)
                self.main.load_extension_themes()
                if active and action != "remove":
                    self.main.enable_extension(key, True)
            self.note.clear()
            self.refresh()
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
