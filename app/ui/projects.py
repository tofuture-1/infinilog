"""Keep each workspace, plugin store and history beside its own config."""
import json
import os
import shutil
import tempfile
import time
import zipfile
from app.core.project_archive import pack, unpack
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets as W
from app.core.config_migration import read_settings
from app.ui.titlebar import Symbol
from app.ui.localization import tr, set_language, is_english
from app.ui.dialogs import dialog_style, install


def project_name(path, default):
    path = Path(path)
    original = path == Path(default)
    label = path.parent / ("projects/default.name" if original else "project.name")
    try:
        name = label.read_text("utf8").strip()
        if name:
            return name
    except (OSError, ValueError):
        pass
    return tr("默认工程", "Default") if original else path.parent.name


def checked_name(root, name, exclude=None, default=None):
    name = name.strip()
    if (not name or len(name) > 64 or name.endswith(".") or (os.path.isreserved(name) if hasattr(os.path, "isreserved") else Path(name).is_reserved())
            or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)):
        raise ValueError(tr("请输入有效的工程名", "Invalid project name"))
    root.mkdir(parents=True, exist_ok=True)
    default = default or root.parent / "infinilog_config.json"
    for other in (default, *root.glob("*/project.json")):
        if other != exclude and project_name(other, default).casefold() == name.casefold():
            raise ValueError(tr("工程已存在", "Project already exists"))
    return name


def rename(path, default, name):
    root = default.parent / "projects"
    if path != default and path.parent.parent != root:
        raise ValueError(tr("仅可重命名本地工程", "Only local projects can be renamed"))
    name = checked_name(root, name, path, default)
    target = root / "default.name" if path == default else path.parent / "project.name"
    temp = target.with_suffix(".name.tmp")
    temp.write_text(name, "utf8")
    temp.replace(target)


def create(root, name, source=None):
    name = checked_name(root, name)
    dest = root / name
    if dest.exists():
        import uuid
        dest = root / uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / "new"
        folder.mkdir()
        config = folder / "project.json"
        (folder / "project.name").write_text(name, "utf8")
        if source and source.exists():
            json.loads(source.read_text("utf-8-sig"))
            shutil.copyfile(source, config)
        else:
            from app.plugins.component_registry import ComponentRegistry
            from app.plugins.extension_store import Store
            settings = {"language": "en" if is_english() else "zh"}
            if source is None:
                store = Store(folder / ".extensions")
                registry = ComponentRegistry(store, {})
                settings["disabled_plugins"] = sorted(set(registry.builtins) | set(store.installed))
            config.write_text(json.dumps(settings), "utf8")
        if source and (source.parent / ".extensions").is_dir():
            shutil.copytree(source.parent / ".extensions", folder / ".extensions")
        folder.rename(dest)
    return dest / "project.json"


class Caption(W.QLabel):
    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()


def project_colors(path, cfg, skins):
    theme = cfg.get("theme", "studio")
    if isinstance(theme, str) and theme.startswith("ext-"):
        from app.plugins.extension_store import Store, verify
        store = Store(path.parent / ".extensions")
        item = store.installed.get(theme[4:])
        if item and item["kind"] == "theme":
            data = verify(item, store.payload(item))
            return tuple(data[k] for k in ("accent", "surface", "edge", "plot"))
        theme = "studio"
    return skins.get(theme, skins["studio"]) if isinstance(theme, str) else skins["studio"]


def style(colors):
    accent, surface, edge, plot = colors
    light = QtGui.QColor(surface).lightness() > 145
    text = "#1c3049" if light else "#e2eaf6"
    muted = "#51657b" if light else "#acbcd2"
    ink = "#101925" if QtGui.QColor(accent).lightness() > 145 else "#ffffff"
    tint = QtGui.QColor(accent)
    tint.setAlpha(42)
    return f"""
        QComboBox, QMenu, QListWidget QLineEdit {{ color:{text}; background:{plot}; padding:4px; border:1px solid {edge}; border-radius:5px; }}
        QMenu::item:selected {{ color:{ink}; background:{accent}; }}
        QComboBox QAbstractItemView {{ color:{text}; background:{plot}; selection-background-color:{accent}; selection-color:{ink}; }}
        QDialog#picker {{ background:{surface}; border:1px solid {edge}; }}
        QLabel, QCheckBox, QToolButton {{ color:{text}; background:transparent; border:none; }}
        QLabel#brand {{ color:{accent}; font-weight:700; letter-spacing:1px; }}
        QLabel#summary {{ color:{muted}; }}
        QLabel#heading {{ font-size:16pt; font-weight:600; }}
        QToolButton:hover {{ background:{edge}; }}
        QListWidget {{ background:{plot}; color:{text}; border:1px solid {edge}; border-radius:9px; padding:4px; outline:0; }}
        QListWidget::item {{ padding:0 12px; border-radius:6px; border:1px solid transparent; }}
        QListWidget::item:hover {{ background:{edge}; }}
        QListWidget::item:selected {{ background:{tint.name(QtGui.QColor.NameFormat.HexArgb)}; border-color:{accent}; color:{text}; }}
        QPushButton {{ padding:7px 14px; background:transparent; color:{text}; border:1px solid {edge}; border-radius:6px; }}
        QPushButton:default {{ background:{accent}; color:{ink}; border-color:{accent}; font-weight:600; }}
        QPushButton:hover {{ border-color:{accent}; }}
        QCheckBox::indicator:checked {{ background:{accent}; border:1px solid {accent}; border-radius:3px; }}
        QCheckBox::indicator:unchecked {{ background:{plot}; border:1px solid {muted}; border-radius:3px; }}
    """


class NameEditor(W.QStyledItemDelegate):
    def setEditorData(self, editor, index):
        editor.setText(index.data(QtCore.Qt.ItemDataRole.UserRole))
        editor.selectAll()

    def setModelData(self, editor, model, index):
        self.save_name(index.row(),editor.text())


def choose(default, current=None, parent=None, skins=None, icon=None):
    language = None
    focus = current
    while True:
        state = {}
        result = picker(default,current,parent,skins,icon,language,focus,state)
        if not state:
            if parent is not None and hasattr(parent,"language"):
                set_language(parent.language)
            if result and language:
                W.QApplication.instance().project_language = (str(result),language)
            return result
        language,focus = state["language"],state["focus"]


def picker(default, current, parent, skins, icon, language, focus, state):
    default = Path(default)
    root = default.parent / "projects"
    index = root / "startup.json"
    paths = [default, *sorted(root.glob("*/project.json"))]
    try:
        prefs = json.loads(index.read_text("utf8"))
    except (OSError, ValueError):
        prefs = {}
    if not isinstance(prefs, dict):
        prefs = {}
    selected = Path(current) if current else next(
        (p for p in paths[1:] if p.parent.name == prefs.get("last")), default)
    if not current and language is None and prefs.get("prompt") is False and (selected != default or not prefs.get("last")):
        return str(selected)
    if selected not in paths:
        paths.append(selected)
    if language:
        set_language(language)
    elif not current:
        try:
            set_language(read_settings(str(selected))[0].get("language", "zh"))
        except (OSError, ValueError):
            set_language("zh")
    def identity(path):
        return "" if path==default else path.parent.name

    pins = prefs.get("pins", [])
    if not isinstance(pins,list):
        pins = []
    recent = prefs.get("recent",{})
    if not isinstance(recent,dict):
        recent = {}
    def sort_key(path):
        stamp = recent.get(identity(path),0)
        return identity(path) not in pins, -(stamp if type(stamp) in (float,int) else 0)
    paths.sort(key=sort_key)

    def persist():
        root.mkdir(exist_ok=True,parents=True)
        prefs.update(pins=pins,recent=recent)
        tmp = index.with_suffix(".tmp")
        tmp.write_text(json.dumps(prefs), "utf8")
        tmp.replace(index)

    install(W.QApplication.instance(), icon)
    dialog = W.QDialog(parent, QtCore.Qt.WindowType.Dialog | QtCore.Qt.WindowType.FramelessWindowHint)
    dialog.setObjectName("picker")
    dialog.setWindowTitle(tr("INFINILOG · 选择工程", "INFINILOG · Projects"))
    layout = W.QVBoxLayout(dialog)
    layout.setContentsMargins(18, 7, 18, 16)
    layout.setSpacing(12)
    header = W.QHBoxLayout()
    if icon:
        dialog.setWindowIcon(QtGui.QIcon(icon))
        logo = W.QLabel()
        logo.setPixmap(dialog.windowIcon().pixmap(24,24))
        header.addWidget(logo)
    brand = Caption("INFINILOG")
    brand.setObjectName("brand")
    header.addWidget(brand, 1)
    languages = W.QComboBox()
    languages.addItems(["简体中文", "English"])
    languages.setCurrentIndex(int(is_english()))
    header.addWidget(languages)
    header.addWidget(Symbol("min", tr("最小化","Minimize"), dialog.showMinimized))
    header.addWidget(Symbol("close", tr("关闭","Close"), dialog.reject))
    layout.addLayout(header)
    heading = W.QLabel(tr("选择工程", "Open a project"))
    heading.setObjectName("heading")
    title_row = W.QHBoxLayout()
    title_row.addWidget(heading,1)
    more = W.QToolButton()
    more.setText("•••")
    more.setToolTip(tr("工程操作","Project actions"))
    title_row.addWidget(more)
    layout.addLayout(title_row)
    items = W.QListWidget()
    items.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    items.setTextElideMode(QtCore.Qt.TextElideMode.ElideRight)
    row_height = max(40, items.fontMetrics().height()+20)
    items.setFixedHeight(row_height * min(5,len(paths)) + 12)
    def refresh_name(item,path):
        name = project_name(path,default)
        item.setData(QtCore.Qt.ItemDataRole.UserRole,name)
        item.setText(("★   " if identity(path) in pins else "") + name +
                     (tr("    ·    当前工程","    ·    Current") if current and path==selected else ""))

    for path in paths:
        item = W.QListWidgetItem(items)
        refresh_name(item,path)
        if path == default or path.parent.parent==root:
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsEditable)
        item.setSizeHint(QtCore.QSize(0,row_height))
        item.setToolTip(str(path))
    layout.addWidget(items)
    summary = W.QLabel()
    summary.setObjectName("summary")
    summary.setWordWrap(True)
    layout.addWidget(summary)

    def preview(index):
        path = paths[index]
        palette = skins or {"studio": ("#779FDF","#111925","#30415a","#0e151f")}
        try:
            cfg = read_settings(str(path))[0] if path.exists() else {}
            colors = project_colors(path, cfg, palette)
            count = len(cfg.get("workspaces") or [None])
            details = [tr("{} 个工作区", "Workspaces: {}").format(count),
                       str(cfg.get("port") or tr("未指定端口", "No port")),
                       str(cfg.get("baudrate",115200)), str(cfg.get("protocol","JustFloat"))]
            summary.setText("   ·   ".join(details))
        except (OSError, ValueError, TypeError, KeyError):
            colors = palette["studio"]
            summary.setText(tr("无法预览工程设置", "Cannot preview settings"))
        dialog.setStyleSheet(style(colors) + dialog_style(colors))

    summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
    items.currentRowChanged.connect(preview)
    items.setCurrentRow(paths.index(Path(focus) if focus and Path(focus) in paths else selected))
    delegate = NameEditor(items)
    def save_name(i,name):
        try:
            rename(paths[i],default,name)
            refresh_name(items.item(i),paths[i])
        except (OSError,ValueError) as exc:
            W.QMessageBox.warning(dialog,"INFINILOG",str(exc))
    delegate.save_name = save_name
    items.setItemDelegate(delegate)
    trigger = W.QAbstractItemView.EditTrigger
    items.setEditTriggers(trigger.SelectedClicked | trigger.EditKeyPressed)
    dialog.setMinimumWidth(min(480, dialog.screen().availableGeometry().width()-16))
    items.setFocus()
    prompt = W.QCheckBox(tr("启动时选择工程", "Choose at startup"))
    prompt.setChecked(prefs.get("prompt") is not False)
    layout.addWidget(prompt)
    row = W.QHBoxLayout()
    layout.addLayout(row)
    result = []

    def reload_picker(code):
        prefs["prompt"] = prompt.isChecked()
        try:
            persist()
        except OSError as exc:
            W.QMessageBox.warning(dialog,"INFINILOG",str(exc))
            return
        state.update(language=code,focus=paths[items.currentRow()])
        dialog.reject()

    languages.activated.connect(lambda i: reload_picker("en" if i else "zh"))

    def accept(mode):
        path = paths[items.currentRow()]
        try:
            if mode:
                source = None
                if mode == 4:
                    source = W.QFileDialog.getOpenFileName(dialog,tr("导入工程","Import project"),"","ZIP (*.zip)")[0]
                    if not source:
                        return
                title = {1:tr("新建工程","New project"),2:tr("复制工程","Copy project"),4:tr("导入工程","Import project")}[mode]
                name,ok = W.QInputDialog.getText(dialog,title,tr("工程名称","Project name"))
                if not ok:
                    return
                path = unpack(source,root,checked_name(root,name)) if source else create(root,name,path if mode==2 else None)
            recent[identity(path)] = time.time()
            prefs.update(last=identity(path),prompt=prompt.isChecked())
            persist()
        except (ValueError,OSError,zipfile.BadZipFile,RuntimeError) as exc:
            W.QMessageBox.warning(dialog,"INFINILOG",str(exc))
            return
        result.append(str(path))
        dialog.accept()

    for mode, label in [(1,tr("新建工程","New project")), (2,tr("复制工程","Copy project")), (0,tr("打开","Open"))]:
        if mode == 0:
            row.addStretch()
        button = W.QPushButton(label)
        if mode == 2:
            button.setToolTip(tr("复制工作区、插件和设置，不复制历史数据", "Copy workspaces, plugins and settings without history"))
        elif mode == 1:
            button.setToolTip(tr("创建空白工程，默认停用全部插件", "Start with all plugins disabled"))
        button.setDefault(mode == 0)
        button.clicked.connect(lambda _, m=mode: accept(m))
        row.addWidget(button)
    def context(pos=None):
        item = items.itemAt(pos) if pos is not None else items.currentItem()
        if not item:
            return
        items.setCurrentItem(item)
        path = paths[items.currentRow()]
        key = identity(path)
        menu = W.QMenu(dialog)
        opening = menu.addAction(tr("打开","Open"))
        editing = menu.addAction(tr("重命名","Rename")+"    F2")
        editing.setEnabled(bool(item.flags() & QtCore.Qt.ItemFlag.ItemIsEditable))
        copy = menu.addAction(tr("复制工程","Copy project"))
        pin = menu.addAction(tr("取消固定","Unpin") if key in pins else tr("固定到顶部","Pin to top"))
        folder = menu.addAction(tr("打开所在目录","Open folder"))
        menu.addSeparator()
        importing = menu.addAction(tr("导入工程…","Import project…"))
        exporting = menu.addAction(tr("导出工程…","Export project…"))
        exporting.setEnabled(path.is_file())
        trash = menu.addAction(tr("移到回收站","Move to Recycle Bin"))
        trash.setEnabled(path!=default and path.parent.parent==root and not (current and path==selected))
        action = menu.exec(items.viewport().mapToGlobal(pos) if pos is not None else more.mapToGlobal(more.rect().bottomLeft()))
        try:
            if action == opening:
                accept(0)
            elif action == editing:
                items.editItem(item)
            elif action == copy:
                accept(2)
            elif action == folder:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path.parent)))
            elif action == pin:
                pins.remove(key) if key in pins else pins.append(key)
                reload_picker(language)
            elif action == importing:
                accept(4)
            elif action == exporting:
                dest = W.QFileDialog.getSaveFileName(dialog,exporting.text(),project_name(path,default)+".zip","ZIP (*.zip)")[0]
                if dest:
                    hist = path.parent / ("infinilog_history.npz" if path==default else "project_history.npz")
                    include = hist.is_file() and W.QMessageBox.question(dialog,"INFINILOG",tr("包含已保存的串口历史？","Include saved serial history?"))==W.QMessageBox.StandardButton.Yes
                    pack(path,dest,hist if include else None)
            elif action == trash:
                if path.parent.resolve().parent!=root.resolve() or path.parent.is_symlink() or (hasattr(path.parent,"is_junction") and path.parent.is_junction()):
                    raise ValueError("Invalid project folder")
                if W.QMessageBox.question(dialog,item.text(),tr("将此工程目录及历史移到回收站？","Move the project directory and history to the Recycle Bin?"),
                                          W.QMessageBox.StandardButton.Yes | W.QMessageBox.StandardButton.No,
                                          W.QMessageBox.StandardButton.No)==W.QMessageBox.StandardButton.Yes:
                    if not QtCore.QFile.moveToTrash(str(path.parent))[0]:
                        raise OSError(tr("无法移到回收站","Could not move to Recycle Bin"))
                    if key in pins:
                        pins.remove(key)
                    recent.pop(key,None)
                    reload_picker(language)
        except (ValueError,OSError,RuntimeError) as exc:
            W.QMessageBox.warning(dialog,"INFINILOG",str(exc))
    items.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
    items.customContextMenuRequested.connect(context)
    more.clicked.connect(lambda:context())
    items.itemDoubleClicked.connect(lambda _: accept(0))
    dialog.exec()
    dialog.deleteLater()
    return result[0] if result else None
