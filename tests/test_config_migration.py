import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests import test_infinilog as fixture
from app.core.config_migration import SCHEMA_VERSION, migrate, read_settings
from infinilog import MainWindow, QtWidgets


class ConfigMigrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.WindowTests.setUpClass()

    def test_legacy_profile_round_trip_through_window(self):
        old = {"version": 1, "theme": "classic", "language": "en", "baudrate": 230400,
               "port": "COM197", "protocol": "FireWater", "bytesize": "7", "parity": "E",
               "stopbits": "2", "flow": "rtscts", "sample_rate": 1024, "save_history": False,
               "channel_names": ["Speed", "Load"], "channel_colors": ["#234567", "#345678"],
               "visible": [True, False], "vendor_extension": {"keep": True}, "current_workspace": 1,
               "workspaces": [{"name": "Only line", "panels": [{"title": "One", "channels": [0], "view_mode": "line"}]},
                              {"name": "Both", "panels": [{"title": "Two", "channels": [1], "view_mode": "mixed"}]}]}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.json"
            path.write_text(json.dumps(old), encoding="utf-8-sig")
            original = path.read_bytes()
            first = MainWindow(str(path))
            try:
                first._refresh_ports()
                self.assertEqual(first.port_combo.currentData(), "COM197")
                self.assertTrue(first._save_now())
            finally:
                first.close()
            self.assertEqual(Path(str(path) + ".v1.bak").read_bytes(), original)
            expected, version = read_settings(path)
            self.assertEqual(version, SCHEMA_VERSION)
            self.assertEqual(expected["vendor_extension"], old["vendor_extension"])
            second = MainWindow(str(path))
            try:
                self.assertEqual(second._serial_format(),
                                 {"data_bits": 7, "parity": "E", "stop_bits": 2, "flow": "rtscts"})
                self.assertEqual(second.baud_combo.currentText(), "230400")
                self.assertEqual(second.protocol_combo.currentData(), "FireWater")
                self.assertEqual(second.sample_rate_spin.value(), 1024)
                self.assertEqual(second.theme, "classic")
                self.assertEqual(second.channel_names[:2], old["channel_names"])
                self.assertEqual(second.channel_palette[:2], old["channel_colors"])
                self.assertEqual(second.channel_visible[:2], old["visible"])
                self.assertEqual([ws["name"] for ws in second.workspaces], ["Only line", "Both"])
                self.assertEqual(second.current_workspace, 1)
                self.assertEqual(second.workspaces[0]["panels"][0].bar_channels, set())
                self.assertEqual(second.panels[0].line_channels, {1})
                self.assertEqual(second.panels[0].bar_channels, {1})
            finally:
                second.close()

    def test_import_menu_backs_up_active_profile_and_keeps_new_settings(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "active.json"
            target.write_text('{"version":2,"theme":"studio","save_history":false}', encoding="utf-8")
            source = Path(folder) / "incoming.json"
            source.write_text('{"theme":"classic","baud":"57600","save_history":false}', encoding="utf-8")
            window = MainWindow(str(target))
            try:
                with patch.object(QtWidgets.QFileDialog, "getOpenFileName", return_value=(str(source), "")),                      patch.object(QtWidgets.QApplication, "exit") as restart:
                    window._import_settings()
                restart.assert_called_once_with(23)
            finally:
                window.close()
            newest, version = read_settings(target)
            self.assertEqual((newest["theme"], newest["baud"], version), ("classic", "57600", SCHEMA_VERSION))
            backup, = target.parent.glob("active.pre-import-*.json")
            self.assertEqual(read_settings(backup)[0]["theme"], "studio")
            self.assertEqual(json.loads(source.read_text(encoding="utf-8"))["theme"], "classic")

    def test_refuses_forward_schema_without_overwriting_it(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "future.json"
            original = '{"version":999,"theme":"future"}'
            path.write_text(original, encoding="utf-8")
            window = MainWindow(str(path))
            try:
                self.assertFalse(window._save_now())
            finally:
                window.close()
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_legacy_top_level_panels_and_templates(self):
        cfg = migrate({"panels": [{"channels": ["0", 1], "view_mode": "bar"}]})
        self.assertEqual(cfg["panels"][0]["line_channels"], [])
        self.assertEqual(cfg["panels"][0]["bar_channels"], [0, 1])
        for invalid in ({"workspaces": None}, {"type": "channels"}, {"version": 999}):
            with self.assertRaises(ValueError):
                migrate(invalid)
