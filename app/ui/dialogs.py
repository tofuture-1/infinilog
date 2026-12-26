"""Common appearance and Qt standard button translations for app dialogs."""
from PySide6 import QtCore, QtGui
from app.ui.localization import is_english


class DialogTranslator(QtCore.QTranslator):
    labels = {
        "OK": "确定", "Cancel": "取消", "Yes": "是", "No": "否", "Apply": "应用",
        "Close": "关闭", "Save": "保存", "Save All": "全部保存", "Open": "打开",
        "Discard": "放弃", "Abort": "中止", "Retry": "重试", "Ignore": "忽略",
        "Yes to All": "全部是", "No to All": "全部否", "Reset": "重置",
        "Restore Defaults": "恢复默认", "Help": "帮助", "Show Details...": "显示详情…",
        "Hide Details...": "隐藏详情…", "Select Color": "选择颜色", "Select Font": "选择字体",
    }

    def isEmpty(self):
        return False

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if not is_english() and context and context.startswith("Q"):
            return self.labels.get(sourceText.replace("&", ""))
        return None


def install(app, icon=None):
    if not hasattr(app, "_dialog_translator"):
        app._dialog_translator = DialogTranslator(app)
        app.installTranslator(app._dialog_translator)
    if icon:
        app.setWindowIcon(QtGui.QIcon(icon))


def dialog_style(colors):
    accent, surface, edge, plot = colors
    text = "#1c3049" if QtGui.QColor(surface).lightness() > 145 else "#e2eaf6"
    ink = "#101925" if QtGui.QColor(accent).lightness() > 145 else "#ffffff"
    return f"""
        QDialog {{ background:{surface}; color:{text}; }}
        QDialog QLabel {{ color:{text}; background:transparent; }}
        QInputDialog QLineEdit {{ padding:6px 9px; background:{plot}; color:{text};
            border:1px solid {edge}; border-radius:7px; selection-background-color:{accent}; selection-color:{ink}; }}
        QInputDialog QLineEdit:focus {{ border-color:{accent}; }}
        QDialog QDialogButtonBox QPushButton, QMessageBox QPushButton, QDialog QPushButton:default {{
            min-width:54px; padding:6px 12px; background:{plot}; color:{text};
            border:1px solid {edge}; border-radius:7px; }}
        QDialog QDialogButtonBox QPushButton:hover, QMessageBox QPushButton:hover {{ border-color:{accent}; }}
        QDialog QDialogButtonBox QPushButton:default, QMessageBox QPushButton:default {{
            background:{accent}; color:{ink}; border-color:{accent}; font-weight:600; }}
    """
