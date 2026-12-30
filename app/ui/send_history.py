"""Project-scoped terminal history. Only successful manual writes are eligible."""
import json
from pathlib import Path
from datetime import datetime

from PySide6 import QtCore as C, QtWidgets as W
from app.ui.localization import tr
from app.ui.serial_commands import LINE_ENDINGS, CommandEditor


class SendHistory(C.QObject):
    delivered = C.Signal(object)

    def __init__(self, main, row):
        super().__init__(main)
        self.main = main
        self.path = Path(str(main.config_path) + ".sent.json")
        self.enabled = main.cfg.get("remember_sent", True)
        self.clear_after = main.cfg.get("clear_after_send", False)
        self.entries = []
        self.cursor = -1
        self.ending = ""
        try:
            records = json.loads(self.path.read_text(encoding="utf8")) if self.enabled else []
            if isinstance(records, list):
                self.entries = [x for x in records if isinstance(x, dict)
                                and all(isinstance(x.get(k), str) for k in ("text", "time", "ending"))
                                and x["ending"] in LINE_ENDINGS and isinstance(x.get("count"), int)
                                and all(type(x.get(k)) is bool for k in ("hex", "escapes"))][:200]
        except (OSError, ValueError):
            pass
        self.options = W.QPushButton()
        self.options.clicked.connect(self.settings)
        self.history = W.QPushButton(tr("历史", "History"))
        self.history.clicked.connect(self.browse)
        row.addWidget(self.options)
        row.addWidget(self.history)
        main.send_hex = W.QCheckBox("HEX", main)
        main.send_escapes = W.QCheckBox(tr("解析转义字符", "Interpret escapes"), main)
        main.send_hex.hide()
        main.send_escapes.hide()
        main.send_hex.toggled.connect(self.label)
        self.label()
        self.delivered.connect(self.accept)
        main.send_edit.installEventFilter(self)
        main.send_edit.textChanged.connect(self.reset)

    def reset(self):
        self.cursor = -1

    def label(self):
        ending = dict(zip(LINE_ENDINGS, (tr("无", "None"), "LF", "CR", "CRLF")))
        mode = "HEX" if self.main.send_hex.isChecked() else "UTF-8"
        self.options.setText(mode + " · " + ending[self.ending])
        self.options.setToolTip(tr("发送格式与行尾", "Format and line ending"))

    def capture(self):
        m = self.main
        return dict(text=m.send_edit.toPlainText(), hex=m.send_hex.isChecked(),
                    escapes=m.send_escapes.isChecked(), ending=self.ending)

    def accept(self, item):
        if self.clear_after and self.capture() == item:
            self.main.send_edit.clear()
        if not self.enabled:
            return
        n = 1
        if self.entries and all(self.entries[0][k] == v for k, v in item.items()):
            n += self.entries.pop(0)["count"]
        self.entries.insert(0, dict(item, time=datetime.now().isoformat(timespec="seconds"), count=n))
        del self.entries[200:]
        self.reset()
        self.persist()

    def persist(self):
        data = json.dumps(self.entries, ensure_ascii=False).encode()
        file = C.QSaveFile(str(self.path))
        if not file.open(C.QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            self.main.statusBar().showMessage(tr("发送历史保存失败", "Failed to save history"), 5000)

    def eventFilter(self, obj, event):
        if event.type() != C.QEvent.Type.KeyPress or event.modifiers() != C.Qt.KeyboardModifier.NoModifier:
            return False
        up, down = C.Qt.Key.Key_Up, C.Qt.Key.Key_Down
        if event.key() not in (up, down) or not self.entries or obj.textCursor().hasSelection():
            return False
        if obj.document().lineCount() > 1:
            return False
        if self.cursor == -1:
            if event.key() == down:
                return False
            self.draft = self.capture()
        index = min(len(self.entries)-1, self.cursor + (1 if event.key() == up else -1))
        self.main._load_command(self.entries[index] if index >= 0 else self.draft)
        self.cursor = index
        return True

    def popup(self, anchor):
        box = W.QFrame(self.main, C.Qt.WindowType.Popup)
        box.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setFrameShape(W.QFrame.Shape.StyledPanel)
        col = W.QVBoxLayout(box)
        col.setSpacing(8)
        return box, col

    def show(self, box, anchor, width):
        area = anchor.screen().availableGeometry()
        pos = anchor.mapToGlobal(anchor.rect().topRight())
        box.resize(min(area.width(), width), min(area.height(), box.sizeHint().height()))
        box.move(max(area.x(), min(area.right(), pos.x()) - box.width()), max(area.y(), pos.y()-box.height()-5))
        box.show()

    def settings(self):
        box, col = self.popup(self.options)
        def group(title, names, current):
            col.addWidget(W.QLabel(title))
            layout = W.QHBoxLayout()
            col.addLayout(layout)
            buttons = W.QButtonGroup(box)
            for i, name in enumerate(names):
                button = W.QPushButton(name)
                button.setCheckable(True)
                buttons.addButton(button, i)
                button.setChecked(i == current)
                layout.addWidget(button)
            return buttons
        fmt = group(tr("发送格式", "Format"), ("UTF-8", "HEX"), int(self.main.send_hex.isChecked()))
        end = group(tr("自动追加行尾", "Append ending"), (tr("无", "None"), "LF", "CR", "CRLF"),
                    LINE_ENDINGS.index(self.ending))
        esc = W.QCheckBox(tr(r"解析正文中的 \r、\n、\t、\\", r"Interpret \r, \n, \t and \\ in text"))
        esc.setChecked(self.main.send_escapes.isChecked())
        esc.setDisabled(bool(fmt.checkedId()))
        fmt.idClicked.connect(lambda i: esc.setDisabled(bool(i)))
        clear = W.QCheckBox(tr("成功发送后清空输入框", "Clear after success"))
        clear.setChecked(self.clear_after)
        col.addWidget(esc)
        col.addWidget(clear)
        apply = W.QPushButton(tr("应用", "Apply"))
        apply.setObjectName("primary")
        def save():
            self.main.send_hex.setChecked(bool(fmt.checkedId()))
            self.main.send_escapes.setChecked(esc.isChecked())
            self.ending = LINE_ENDINGS[end.checkedId()]
            self.clear_after = clear.isChecked()
            self.main._schedule_save()
            self.label()
            box.close()
        apply.clicked.connect(save)
        col.addWidget(apply)
        self.show(box, self.options, 340)

    def browse(self):
        box, col = self.popup(self.history)
        query = W.QLineEdit()
        query.setPlaceholderText(tr("搜索发送历史 · 单击回填，不发送", "Search · click to recall without sending"))
        col.addWidget(query)
        view = W.QListWidget()
        view.setMinimumHeight(145)
        col.addWidget(view)
        empty = W.QLabel()
        empty.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
        empty.setMinimumHeight(145)
        col.addWidget(empty)

        def selection():
            for index in (0, 1):
                row.itemAt(index).widget().setEnabled(view.currentItem() is not None)

        def refresh():
            view.clear()
            for item in self.entries:
                if query.text().casefold() not in item["text"].casefold():
                    continue
                mode = "HEX" if item["hex"] else "UTF-8"
                line = W.QListWidgetItem(f"{item['time'][11:]}   {mode}   ×{item['count']}    " + item["text"].replace("\n", " ↵ ")[:120])
                line.setData(256, item)
                line.setToolTip(item["time"] + "   " + item["ending"])
                view.addItem(line)
            message = tr("没有匹配的记录", "No matches") if self.entries else tr(
                "成功发送后，记录会显示在这里", "Successful sends will appear here")
            if not self.enabled and not self.entries:
                message = tr("已关闭发送历史", "Send history is disabled")
            empty.setText(message)
            empty.setVisible(not view.count())
            view.setVisible(bool(view.count()))
            row.itemAt(2).widget().setEnabled(bool(self.entries))
            selection()

        def load(line):
            self.main._load_command(line.data(256))
            box.close()
            self.main.send_edit.setFocus()
        def delete():
            if view.currentItem():
                self.entries.remove(view.currentItem().data(256))
                self.persist()
                self.reset()
                refresh()
        def clear():
            if W.QMessageBox.question(box, tr("发送历史", "History"), tr("清空当前工程的发送历史？", "Clear this project’s history?")) == W.QMessageBox.StandardButton.Yes:
                self.entries.clear()
                self.persist()
                self.reset()
                refresh()
        def favorite():
            if not view.currentItem():
                return
            item = view.currentItem().data(256)
            commands = self.main.command_presets
            box.close()
            if len(commands.presets) >= 500:
                return commands._error(tr("最多保存 500 条命令", "The preset limit is 500 commands"))
            editor = CommandEditor(self.main, dict(item, group=tr("收藏", "Favorites"), name=item["text"][:24]))
            if editor.exec():
                commands.presets.append(editor.result_item)
                commands._refresh(len(commands.presets)-1)
                commands.changed.emit()
        query.textChanged.connect(refresh)
        # Keep a single click available for selecting, deleting and saving.
        view.itemClicked.connect(lambda line: self.main._load_command(line.data(256)))
        view.itemActivated.connect(load)

        row = W.QHBoxLayout()
        col.addLayout(row)
        for label, action in ((tr("存为命令", "Save preset"), favorite), (tr("删除", "Delete"), delete),
                              (tr("清空", "Clear"), clear)):
            button = W.QPushButton(label)
            button.clicked.connect(action)
            row.addWidget(button)
        view.currentItemChanged.connect(selection)
        refresh()
        self.show(box, self.history, 425)
        query.setFocus()
