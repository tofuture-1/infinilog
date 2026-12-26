import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6 import QtCore, QtWidgets, QtTest
from app.ui.projects import create, choose, rename, project_name
from app.ui.workspace_widgets import TimeRangeSlider


class ProjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_clone_and_resume(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "infinilog_config.json"
            source.write_text(json.dumps(dict(theme="classic", workspaces=[1], baudrate=230400)))
            (base / ".extensions").mkdir()
            (base / ".extensions" / "test.json").write_text("{}")
            (base / "infinilog_history.npz").write_bytes(b"old")
            root = base / "projects"
            dest = create(root, "motor", source)
            self.assertEqual(source.read_bytes(), dest.read_bytes())
            self.assertTrue((dest.parent / ".extensions" / "test.json").exists())
            self.assertFalse(list(dest.parent.glob("*.npz")))
            blank = create(root, "blank")
            from app.plugins.component_registry import ComponentRegistry
            from app.plugins.extension_store import Store
            registry = ComponentRegistry(Store(blank.parent / ".extensions"), json.loads(blank.read_text()))
            self.assertEqual(registry.kinds(), ["plot"])
            self.assertTrue(set(registry.builtins).issubset(registry.disabled))
            rename(dest, source, "Motor B")
            self.assertEqual(project_name(dest, source), "Motor B")
            self.assertEqual(source.read_bytes(), dest.read_bytes())
            with self.assertRaises(ValueError):
                rename(blank, source, "motor b")
            rename(dest, source, "motor")
            for invalid in ("..", "../out", "motor", ""):
                with self.assertRaises(ValueError):
                    create(root, invalid)
            (root / "startup.json").write_text(json.dumps(dict(last="motor", prompt=False)))
            self.assertEqual(choose(source), str(dest))

    def test_handles(self):
        slider = TimeRangeSlider()
        slider.resize(418,24)
        slider.sync((0,100),(25,75))
        for a,b,expected in [(109,49,(10,75)),(309,329,(10,80)),(169,209,(20,90))]:
            button = QtCore.Qt.MouseButton.LeftButton
            QtTest.QTest.mousePress(slider,button,pos=QtCore.QPoint(a,12))
            QtTest.QTest.mouseMove(slider,QtCore.QPoint(b,12))
            QtTest.QTest.mouseRelease(slider,button,pos=QtCore.QPoint(b,12))
            self.assertEqual(slider.selection,expected)

    def test_picker_previews_selected_skin(self):
        from infinilog import SKINS
        with TemporaryDirectory() as tmp:
            default = Path(tmp) / "default.json"
            default.write_text('{"theme":"iris"}')
            next_path = create(default.parent / "projects", "bench")
            next_path.write_text('{"theme":"daylight"}')
            seen = []
            def switch():
                dialog = QtWidgets.QApplication.activeModalWidget()
                seen.append(dialog.styleSheet())
                dialog.findChild(QtWidgets.QListWidget).setCurrentRow(1)
                seen.append(dialog.styleSheet())
                dialog.reject()
            QtCore.QTimer.singleShot(10, switch)
            self.assertIsNone(choose(default, skins=SKINS))
            self.assertIn(SKINS["iris"][0], seen[0])
            self.assertIn(SKINS["daylight"][0], seen[1])

    def test_dialog_languages(self):
        from app.ui.dialogs import install
        from app.ui.localization import set_language, is_english
        original = "en" if is_english() else "zh"
        install(self.app)
        try:
            for lang, labels in (("zh", {"确定","取消"}), ("en", {"OK","Cancel"})):
                set_language(lang)
                dialog = QtWidgets.QInputDialog()
                dialog.setInputMode(QtWidgets.QInputDialog.InputMode.TextInput)
                dialog.show()
                self.assertEqual({b.text() for b in dialog.findChildren(QtWidgets.QPushButton)}, labels)
                dialog.close()
        finally:
            set_language(original)
