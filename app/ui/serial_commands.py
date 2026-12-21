"""Grouped serial command presets and the shared payload encoder."""
import json
from pathlib import Path
import re

from PySide6 import QtCore, QtWidgets

from app.ui.localization import tr


LINE_ENDINGS = ("", "\\n", "\\r", "\\r\\n")
_ESCAPES = {"r": "\r", "n": "\n", "t": "\t", "\\": "\\"}


def encode_payload(text, hex_mode, ending, escapes=False):
    if hex_mode:
        payload = bytes.fromhex(re.sub(r"[\s,;:-]+", "", text))
    else:
        if escapes:
            text = re.sub(r"\\([rnt\\])", lambda match: _ESCAPES[match[1]], text)
        payload = text.encode("utf-8")
    return payload + ending.replace("\\r", "\r").replace("\\n", "\n").encode("ascii")


def validate_presets(presets):
    if not isinstance(presets, list) or len(presets) > 500:
        raise ValueError(tr("命令文件无效"))
    for item in presets:
        if not isinstance(item, dict) or any(
            not isinstance(item.get(key), str) for key in ("group", "name", "text", "ending", "notes")
        ) or not item["name"].strip() or item["ending"] not in LINE_ENDINGS or not isinstance(item.get("hex"), bool):
            raise ValueError(tr("命令文件无效"))
        if not isinstance(item.get("escapes", False), bool):
            raise ValueError(tr("命令文件无效"))
        encode_payload(item["text"], item["hex"], item["ending"], item.get("escapes", False))
    return presets


class CommandEditor(QtWidgets.QDialog):
    def __init__(self, parent, item):
        super().__init__(parent)
        self.setWindowTitle(tr("命令"))
        self.resize(460, 360)
        form = QtWidgets.QFormLayout(self)
        self.group = QtWidgets.QLineEdit(item.get("group", ""))
        self.name = QtWidgets.QLineEdit(item.get("name", ""))
        self.payload = QtWidgets.QPlainTextEdit(item.get("text", ""))
        self.hex_mode = QtWidgets.QCheckBox(tr("十六进制"))
        self.hex_mode.setChecked(item.get("hex", False))
        self.escapes = QtWidgets.QCheckBox(tr("解析 \\r、\\n、\\t 转义", "Interpret \\r, \\n and \\t escapes"))
        self.escapes.setChecked(item.get("escapes", False))
        self.hex_mode.toggled.connect(self.escapes.setDisabled)
        self.escapes.setDisabled(self.hex_mode.isChecked())
        self.ending = QtWidgets.QComboBox()
        for ending in LINE_ENDINGS:
            self.ending.addItem(ending or tr("无"), ending)
        self.ending.setCurrentIndex(self.ending.findData(item.get("ending", "")))
        self.notes = QtWidgets.QLineEdit(item.get("notes", ""))
        for label, control in (
            ("命令组", self.group), ("名称", self.name), ("发送内容", self.payload), ("行尾", self.ending),
            ("注释", self.notes),
        ):
            form.addRow(tr(label), control)
        form.addRow(self.hex_mode, self.escapes)
        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton(tr("确定"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(tr("取消"), QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self):
        self.result_item = {
            "group": self.group.text().strip(), "name": self.name.text().strip(),
            "text": self.payload.toPlainText(), "hex": self.hex_mode.isChecked(),
            "escapes": self.escapes.isChecked(), "ending": self.ending.currentData(), "notes": self.notes.text(),
        }
        try:
            validate_presets([self.result_item])
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, tr("命令"), str(exc))
            return
        self.accept()


class CommandPresets(QtWidgets.QWidget):
    changed = QtCore.Signal()
    send_requested = QtCore.Signal(bytes)
    load_requested = QtCore.Signal(dict)

    def __init__(self, presets):
        super().__init__()
        try:
            self.presets = validate_presets(presets)
        except ValueError:
            self.presets = []
        layout = QtWidgets.QVBoxLayout(self)
        actions = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel(tr("命令"))
        title.setObjectName("sidebarHeading")
        actions.addWidget(title)
        actions.addStretch()
        more = QtWidgets.QToolButton()
        more.setText("⋯")
        more.setToolTip(tr("管理命令", "Manage commands"))
        more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(more)
        for label, callback in (
            ("新增", lambda: self._edit(False)), ("编辑", lambda: self._edit(True)), ("删除", self._delete),
            ("导入", self._import), ("导出", self._export),
        ):
            menu.addAction(tr(label), callback)
        more.setMenu(menu)
        actions.addWidget(more)
        layout.addLayout(actions)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels([tr("命令"), tr("发送内容"), tr("注释")])
        self.tree.setColumnHidden(1, True)
        self.tree.setColumnHidden(2, True)
        self.tree.setMinimumHeight(70)
        self.tree.itemDoubleClicked.connect(lambda item, _: self._edit(True) if item.parent() else None)
        layout.addWidget(self.tree, 1)
        buttons = QtWidgets.QHBoxLayout()
        for label, callback in (("载入到发送框", self._load), ("发送", self._send)):
            button = QtWidgets.QPushButton(tr(label))
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self._refresh()

    def _refresh(self, selected=None):
        self.tree.clear()
        groups = {}
        for index, preset in enumerate(self.presets):
            group = preset["group"]
            if group not in groups:
                groups[group] = QtWidgets.QTreeWidgetItem(self.tree, [group or tr("命令")])
            entry = QtWidgets.QTreeWidgetItem(groups[group], [
                preset["name"], preset["text"].replace("\n", "\\n")[:200], preset["notes"],
            ])
            entry.setData(0, QtCore.Qt.ItemDataRole.UserRole, index)
            entry.setToolTip(0, "\n".join(filter(None, (preset["text"][:200], preset["notes"]))))
            if index == selected:
                self.tree.setCurrentItem(entry)
        self.tree.expandAll()

    def _index(self):
        item = self.tree.currentItem()
        return item.data(0, QtCore.Qt.ItemDataRole.UserRole) if item else None

    def _edit(self, existing):
        index = self._index()
        if existing and index is None:
            return
        if not existing and len(self.presets) >= 500:
            self._error(tr("最多保存 500 条命令", "The preset limit is 500 commands"))
            return
        selected = self.tree.currentItem()
        group = selected.text(0) if selected and not selected.parent() else ""
        item = self.presets[index] if existing else {"group": group}
        editor = CommandEditor(self, item)
        if not editor.exec():
            return
        if existing:
            self.presets[index] = editor.result_item
        else:
            index = len(self.presets)
            self.presets.append(editor.result_item)
        self._refresh(index)
        self.changed.emit()

    def _delete(self):
        index = self._index()
        if index is not None and QtWidgets.QMessageBox.question(
            self, tr("删除"), tr("确认删除命令？")
        ) == QtWidgets.QMessageBox.StandardButton.Yes:
            del self.presets[index]
            self._refresh()
            self.changed.emit()

    def _load(self):
        index = self._index()
        if index is not None:
            self.load_requested.emit(dict(self.presets[index]))

    def _send(self):
        index = self._index()
        if index is not None:
            item = self.presets[index]
            self.send_requested.emit(encode_payload(item["text"], item["hex"], item["ending"], item.get("escapes", False)))

    def _import(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("导入"), "", "JSON (*.json)")
        if not path:
            return
        try:
            with Path(path).open(encoding="utf-8-sig") as file:
                text = file.read(2_000_001)
            if len(text) > 2_000_000:
                raise ValueError(tr("命令文件无效"))
            self.presets = validate_presets(self.presets + validate_presets(json.loads(text)))
        except (OSError, ValueError) as exc:
            self._error(str(exc))
            return
        self._refresh()
        self.changed.emit()

    def _export(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("导出"), "commands.json", "JSON (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self.presets, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self._error(str(exc))

    def _error(self, message):
        QtWidgets.QMessageBox.warning(self, tr("命令"), message)
