"""采集、CSV 和紧凑布局回归测试（无需物理串口）。"""
import csv
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from infinilog import (
    CHANNEL_MIME, JF_TAIL, ChannelBuffer, CsvExport, MainWindow, QtCore, QtGui, QtWidgets,
    SerialWorker, np, peak_samples, serial,
)
from PySide6 import QtTest
from app.ui.serial_commands import encode_payload


class CaptureTests(unittest.TestCase):
    def test_revoking_command_prevents_pending_serial_write(self):
        source = SerialWorker(ChannelBuffer(capacity=8), "test", 115200, "RawData")
        source.ser = Mock(is_open=True)
        permitted = Mock(return_value=True)
        completed = Mock()
        self.assertTrue(source.send(b"PING", completed=completed, permitted=permitted))
        permitted.return_value = False
        source._write_pending()
        source.ser.write.assert_not_called()
        completed.assert_called_once_with("cancelled", 0)

    def test_command_payload_supports_text_hex_and_line_endings(self):
        self.assertEqual(encode_payload(r"set\r\n", False, r"\n", True), b"set\r\n\n")
        self.assertEqual(encode_payload("AA, 01 ff", True, r"\r"), bytes.fromhex("aa01ff0d"))
    def test_serial_loopback_queues_send_and_receives_samples(self):
        link = serial.serial_for_url("loop://", timeout=0.02, write_timeout=0.2)
        buffer = ChannelBuffer(capacity=100)
        source = SerialWorker(buffer, "loop", 115200, "JustFloat")
        samples = np.array([1, 2, 3], dtype="<f4")
        payload = (samples.tobytes() + JF_TAIL) * 8
        with patch("infinilog.serial.Serial", return_value=link):
            source.start()
            try:
                deadline = time.monotonic() + 3
                while not source.send(payload) and time.monotonic() < deadline:
                    time.sleep(0.005)
                while source.frames < 7 and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertGreaterEqual(source.frames, 7)
                self.assertEqual(source.tx_bytes, len(payload))
                ts, values = buffer.export()
                self.assertTrue(np.all(np.diff(ts) >= 0))
                np.testing.assert_equal(values[:, -1], samples)
            finally:
                source.stop()
                self.assertTrue(source.wait(3000))
    def test_ring_wrap_and_narrower_source_preserve_channels(self):
        buffer = ChannelBuffer(capacity=5)
        source = SerialWorker(buffer, "test", 921600, "JustFloat", sample_rate=1000)
        wide = np.array([2, 8], dtype=np.float32)
        narrow = np.array([3], dtype=np.float32)
        source._append_batch([wide] * 4, 0.010)
        source._append_batch([narrow] * 3, 0.050)
        ts, values = buffer.export()
        np.testing.assert_allclose(ts, [0.009, 0.010, 0.011, 0.012, 0.013])
        np.testing.assert_equal(values[1], [8, 8, np.nan, np.nan, np.nan])
        bounds, selected = buffer.snapshot_range(0.0095, 0.0125)
        np.testing.assert_allclose(bounds, [0.010, 0.011, 0.012])
        np.testing.assert_equal(selected[0], [2, 3, 3])
        restored = ChannelBuffer(capacity=4)
        restored.load(ts, values)
        restored.append(wide, 1.0)
        saved_ts, saved_data = restored.export()
        np.testing.assert_allclose(saved_ts, [0.011, 0.012, 0.013, 1.0])
        np.testing.assert_equal(saved_data[1], [np.nan, np.nan, np.nan, 8])
        source._clock_synced = False  # 串口暂停期间解除时钟同步
        source._append_batch([narrow], 1.5)
        self.assertEqual(buffer.latest_ts(), 1.5)

    def test_peak_samples_keep_pulses_and_original_times(self):
        ts = np.arange(10000, dtype=float) / 1000
        data = np.zeros((2, ts.size), dtype=np.float32)
        data[0, 431] = 50
        data[1, 432] = -90
        data[1, 434] = np.nan
        x, y = peak_samples(ts, data, 240)
        self.assertLessEqual(x.shape[1], 240)
        self.assertEqual(x[0, y[0].argmax()], ts[431])
        self.assertEqual(x[1, np.nanargmin(y[1])], ts[432])
        self.assertIn(ts[434], x[1, np.isnan(y[1])])
        np.testing.assert_equal(x[:, -1], ts[-1])
        self.assertTrue(np.all(np.diff(x, axis=1) >= 0))
        x, y = peak_samples(ts, data[:1], 240)
        self.assertEqual(x[0, y[0].argmax()], ts[431])
        self.assertEqual(x[0, -1], ts[-1])

    def test_csv_drains_pending_frames_and_pads_missing_channels(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "录制.csv"
            job = CsvExport(path, ("俯仰", "横滚"))
            job.start()
            job.append(0.25, np.array([2.0, np.nan], np.float32))
            job.append(0.50, np.array([3.0], np.float32))
            job.finish()
            job.append(0.75, np.array([4.0], np.float32))
            job.join(5)
            self.assertFalse(job.is_alive())
            self.assertFalse(job.error)
            with path.open(encoding="utf-8-sig", newline="") as file:
                self.assertEqual(list(csv.reader(file)), [
                    ["time_s", "俯仰", "横滚"], ["0.25", "2.0", ""], ["0.5", "3.0", ""],
                ])
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_csv_overflow_preserves_partial_and_existing_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "existing.csv"
            path.write_text("existing", encoding="utf-8")
            job = CsvExport(path, ("通道1",))
            frame = np.array([1], np.float32)
            for i in range(job.pending.maxsize + 1):
                job.append(i, frame)
            job.start()
            job.join(5)
            self.assertFalse(job.is_alive())
            self.assertIn("写盘积压超过缓冲上限", job.error)
            self.assertTrue(Path(job.partial_path).is_file())
            self.assertEqual(job.rows, job.pending.maxsize)
            self.assertEqual(path.read_text(encoding="utf-8"), "existing")


class WindowTests(unittest.TestCase):
    def test_unfocused_wheel_and_time_slider(self):
        window = self.window
        spin = window.window_spin
        window.left_scroll.ensureWidgetVisible(spin)
        self.app.processEvents()

        def wheel():
            point = spin.rect().center()
            event = QtGui.QWheelEvent(
                QtCore.QPointF(point), QtCore.QPointF(spin.mapToGlobal(point)),
                QtCore.QPoint(), QtCore.QPoint(0, 120), QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False,
            )
            QtWidgets.QApplication.sendEvent(spin, event)

        window.settings_btn.setFocus()
        before = spin.value()
        wheel()
        self.assertEqual(spin.value(), before)
        spin.setFocus()
        self.assertTrue(spin.hasFocus())
        wheel()
        self.assertEqual(spin.value(), before + 1)

        slider = window.panels[0].time_slider
        panel = window.panels[0]
        slider.sync((0.0, 100.0), (25.0, 50.0))
        QtTest.QTest.keyClick(slider, QtCore.Qt.Key.Key_Right)
        np.testing.assert_allclose(panel.plot.viewRange()[0], [26.0, 51.0])
        self.assertFalse(panel.follow.isChecked())
        center = slider._pixel(sum(slider.selection)/2)
        middle = QtCore.QPoint(round(center), slider.height() // 2)
        QtTest.QTest.mousePress(slider, QtCore.Qt.MouseButton.LeftButton, pos=middle)
        moved = middle + QtCore.QPoint(12, 0)
        event = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove, QtCore.QPointF(moved), QtCore.QPointF(slider.mapToGlobal(moved)),
            QtCore.Qt.MouseButton.NoButton, QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        QtWidgets.QApplication.sendEvent(slider, event)
        QtTest.QTest.mouseRelease(slider, QtCore.Qt.MouseButton.LeftButton, pos=moved)
        start, end = panel.plot.viewRange()[0]
        self.assertGreater(start, 26)
        self.assertAlmostEqual(end - start, 25)

    def test_auto_and_compact_span(self):
        window = self.window
        panel = window.panels[0]
        for seconds in (15.354331, 0.000053, 0.003123):
            panel.time_scale.setValue(seconds)
            panel.time_scale.grab()
            self.assertAlmostEqual(panel.time_scale.value(), seconds, places=6)
        panel.auto_y.setChecked(False)
        window._plot_shortcut("auto_y")
        self.assertTrue(panel.auto_y.isChecked())
        panel.bars.setOpts(height=[4,-2], x=[0,1], width=0.5)
        panel.bars.show()
        window._plot_shortcut("fit_btn")
        self.assertFalse(panel.auto_y.isChecked())

    def test_fixed_history_scale_and_independent_zoom(self):
        window = self.window
        panel = window.panels[0]
        window.history_spin.setValue(60)
        window.buffer.append(np.array([1], np.float32), 0.0)
        window.buffer.append(np.array([2], np.float32), 4.0)
        panel.set_time_view(1, 4)
        window._update_plots_from_buffer()
        slider = panel.time_slider
        self.assertEqual(slider.bounds, (-56, 4))
        first_spacing = slider._pixel(4) - slider._pixel(3)
        window.buffer.append(np.array([3], np.float32), 8.0)
        window._update_plots_from_buffer()
        self.assertEqual(slider.bounds, (-52, 8))
        self.assertAlmostEqual(slider._pixel(8) - slider._pixel(7), first_spacing)

        panel.time_scale.setValue(2.0)
        np.testing.assert_allclose(panel.plot.viewRange()[0], [1.5, 3.5])
        window._update_plots_from_buffer()
        QtTest.QTest.keyClick(slider, QtCore.Qt.Key.Key_End)
        np.testing.assert_allclose(panel.plot.viewRange()[0], [6, 8])
        panel.follow.setChecked(True)
        window.buffer.append(np.array([4], np.float32), 9.0)
        window._update_plots_from_buffer()
        np.testing.assert_allclose(panel.plot.viewRange()[0], [7, 9])

    def test_workbench_sidebar_and_connection_lamp(self):
        window = self.window
        window.connection_btn.click()
        self.assertFalse(window.left_scroll.isHidden())
        window.commands_btn.click()
        self.assertIs(window.sidebar.currentWidget(), window.command_presets)
        self.assertNotIn("命令", [window.bottom_tabs.tabText(i) for i in range(window.bottom_tabs.count())])
        window.connection_btn.click()
        self.assertIs(window.sidebar.currentWidget(), window.connection_pages)
        self.assertIs(window.connection_pages.currentWidget(), window.left_scroll)
        self.assertEqual(window.connection_lamp.state, "off")
        source = SerialWorker(window.buffer, "test", 115200, "RawData")
        window.worker = source
        try:
            window._refresh_connection_lamp(1.0)
            self.assertEqual(window.connection_lamp.state, "opening")
            source.ser = Mock(is_open=True)
            window._refresh_connection_lamp(1.1)
            self.assertEqual(window.connection_lamp.state, "opening")
            self.assertTrue(window.connection_lamp.bright)
            window._refresh_connection_lamp(1.9)
            self.assertEqual(window.connection_lamp.state, "waiting")
            source.rx_bytes += 1
            window._refresh_connection_lamp(2.0)
            self.assertEqual(window.connection_lamp.state, "receiving")
            window._refresh_connection_lamp(2.8)
            self.assertEqual(window.connection_lamp.state, "waiting")
        finally:
            window.worker = None
        window._refresh_connection_lamp(3.0)
        self.assertEqual(window.connection_lamp.state, "off")
        self.assertFalse(window.left_scroll.isHidden())

    def test_english_and_theme_setting_load(self):
        path = Path(self.tmp.name) / f"{Path(self.tmp.name).name}-english.json"
        path.write_text('{"language":"en","theme":"classic","save_history":false}', encoding="utf-8")
        window = MainWindow(str(path))
        window.qsettings = self.window.qsettings
        self.addCleanup(window.close)
        self.assertEqual(window.connect_btn.text(), "Connect")
        self.assertEqual(window.channel_names[0], "Channel 1")
        self.assertEqual(window.panels[0].plot.backgroundBrush().color().name(), "#0b1016")
        window.theme = "studio"
        window._apply_style()
        self.assertEqual(window.panels[0].plot.backgroundBrush().color().name(), "#0e151f")
        for skin, background, accent in (("jade", "#0c171a", "#64c9b5"), ("iris", "#14121e", "#b29bf5")):
            window.theme = skin
            window._apply_style()
            self.assertEqual(window.panels[0].plot.backgroundBrush().color().name(), background)
            self.assertEqual(window.panels[0].time_slider.accent.name(), accent)

    def test_local_api_uses_live_samples_and_creates_visible_read(self):
        window = self.window
        window._start_demo()
        QtTest.QTest.qWait(160)
        window._toggle_ai()
        api = window.read_api
        local_client = build_opener(ProxyHandler({}))

        def read(url):
            request = Request(url, headers={"Authorization": f"Bearer {api.token}", "X-Reader": "regression"})
            with local_client.open(request, timeout=2) as response:
                return json.load(response)

        try:
            local_client.open(api.url, timeout=2).close()
        except HTTPError as exc:
            self.assertEqual(exc.code, 401)
        except URLError as exc:
            if isinstance(exc.reason, PermissionError):
                self.skipTest("Loopback sockets are disabled in this execution sandbox")
            raise
        else:
            self.fail("The sample endpoint accepted a request without a token")
        payload = read(api.url + "?limit=10&channels=2,4")
        self.assertEqual([c["index"] for c in payload["channels"]], [2, 4])
        self.assertEqual(len(payload["rows"]), 10)
        self.assertEqual(len(payload["rows"][0]), 3)
        raw = read(api.url.replace("/samples", "/raw?limit=64"))
        self.assertEqual(sum(chunk["bytes"] for chunk in raw["chunks"]), 64)
        deadline = time.monotonic() + 2
        while len(window.ai_events) < 2 and time.monotonic() < deadline:
            QtTest.QTest.qWait(20)
            window._poll_ai()
        self.assertEqual(len(window.ai_events), 2)
        window.ai_list.setCurrentIndex(0)
        self.assertEqual(window.ai_preview.rowCount(), 2)
        self.assertEqual(window._selected_ai_payload(), payload)
        window._show_ai_range()
        np.testing.assert_allclose(window.panels[0].plot.viewRange()[0], [payload["rows"][0][0], payload["rows"][-1][0]])

        def send(name, group=""):
            return local_client.open(Request(
                api.url.replace("/samples", "/send"),
                data=json.dumps({"group": group, "name": name}).encode(),
                headers={"Authorization": f"Bearer {api.token}", "X-Reader": "regression",
                         "Content-Type": "application/json"},
            ), timeout=2)

        with self.assertRaises(HTTPError) as exc:
            send("echo", "test")
        self.assertEqual(exc.exception.code, 403)
        window._stop_source()
        fixture = np.array([123.0, -42.0], dtype="<f4")
        data = (fixture.tobytes() + JF_TAIL) * 4
        window.command_presets.presets = [
            {"group": "test", "name": "echo", "text": data.hex(), "hex": True, "ending": "", "notes": ""},
        ]
        serial_link = serial.serial_for_url("loop://", timeout=0.02, write_timeout=0.2)
        with patch("infinilog.serial.Serial", return_value=serial_link):
            worker = SerialWorker(window.buffer, "loop://", 115200, "JustFloat",
                                  time_offset=window.buffer.latest_ts() + 0.1)
            window.worker = worker
            window._wire_source(worker)
            worker.start()
            deadline = time.monotonic() + 2
            while worker.ser is None and time.monotonic() < deadline:
                QtTest.QTest.qWait(20)
            window.ai_allow_send.setChecked(True)
            commands = read(api.url.replace("/samples", "/commands"))
            self.assertEqual(commands["commands"], [{"group": "test", "name": "echo"}])
            with self.assertRaises(HTTPError) as exc:
                send("unknown", "test")
            self.assertEqual(exc.exception.code, 404)
            with send("echo", "test") as response:
                self.assertEqual(response.status, 202)
                result_path = json.load(response)["result"]
            deadline = time.monotonic() + 2
            while worker.frames < 2 and time.monotonic() < deadline:
                QtTest.QTest.qWait(20)
            self.assertGreaterEqual(worker.frames, 2)
            result = read(api.url.replace("/samples", result_path))
            self.assertEqual(result["status"], "sent")
            self.assertEqual(result["written"], len(data))
            window._collect_terminal_tx(worker)
            window._update_raw_view()
            self.assertIn("[AI TX]", window.raw_edit.toPlainText())
            window._poll_ai()
            window.ai_list.setCurrentIndex(window.ai_list.count() - 1)
            self.assertEqual(window._selected_ai_payload()["command"], result)
            self.assertEqual(window.ai_preview.rowCount(), 1)
            self.assertEqual(read(api.url + "?limit=1&channels=1,2")["rows"][-1][1:], fixture.tolist())
            window._stop_source()
            with self.assertRaises(HTTPError) as exc:
                send("echo", "test")
            self.assertEqual(exc.exception.code, 403)
        window._toggle_ai()
        self.assertIsNone(window.read_api)

    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setFont(QtGui.QFont("Microsoft YaHei UI", 9))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = Path(self.tmp.name) / f"{Path(self.tmp.name).name}.json"
        settings = json.loads((Path(__file__).resolve().parents[1] / "examples" / "demo_config.json").read_text(encoding="utf-8"))
        settings["version"] = 2
        settings["save_history"] = False
        settings["current_workspace"] = 0
        config.write_text(json.dumps(settings), encoding="utf-8")
        self.window = MainWindow(str(config))
        self.window.qsettings = QtCore.QSettings(
            str(Path(self.tmp.name) / "window.ini"), QtCore.QSettings.Format.IniFormat,
        )
        def dispose():
            self.window.close()
            self.window.deleteLater()
            QtCore.QCoreApplication.sendPostedEvents(self.window, QtCore.QEvent.Type.DeferredDelete)
        self.addCleanup(dispose)
        self.window.show()
        self.app.processEvents()

    def test_left_fields_accept_typed_values_and_channel_rename_reopens(self):
        window = self.window
        for field, value in ((window.window_spin, 24), (window.history_spin, 150),
                             (window.snap_spin, 12), (window.sample_rate_spin, 12345)):
            editor = field.lineEdit()
            window.left_scroll.ensureWidgetVisible(field)
            QtTest.QTest.mouseClick(editor, QtCore.Qt.MouseButton.LeftButton)
            QtTest.QTest.keyClick(editor, QtCore.Qt.Key.Key_A, QtCore.Qt.KeyboardModifier.ControlModifier)
            QtTest.QTest.keyClicks(editor, str(value))
            QtTest.QTest.keyClick(editor, QtCore.Qt.Key.Key_Return)
            self.assertEqual(field.value(), value)
        row = window.rows[0]
        for name in ("First", "Second"):
            QtTest.QTest.mouseDClick(row, QtCore.Qt.MouseButton.LeftButton, pos=row.edit.geometry().center())
            self.assertTrue(row.edit.hasFocus())
            window._rebuild_channels(2)
            self.assertIs(row, window.rows[0])
            QtTest.QTest.keyClicks(row.edit, name)
            QtTest.QTest.keyClick(row.edit, QtCore.Qt.Key.Key_Return)
            self.assertTrue(row.edit.isReadOnly())
            self.assertEqual(window.channel_names[0], name)

    def test_auto_y_holds_small_jitter_and_expands_for_outlier(self):
        window = self.window
        panel = window.panels[0]
        panel.auto_y.setChecked(True)
        panel.select_channels([0])
        curve = panel.curves[0]
        curve.setData([0., 1.], [1.0, 1.01])
        panel.update_auto_y(now=1.)
        original = tuple(panel.plot.viewRange()[1])
        for n in range(2, 24):
            delta = 0.0004 if n % 2 else -0.0004
            curve.setData([0., 1.], [1.0 + delta, 1.01 + delta])
            panel.update_auto_y(now=n * 0.2 + 1)
            self.assertEqual(tuple(panel.plot.viewRange()[1]), original)
        curve.setData([0., 1.], [1., 1.5])
        panel.update_auto_y(now=7.)
        self.assertGreater(panel.plot.viewRange()[1][1], 1.5)

    def test_plot_time_controls_do_not_overlap_when_compact(self):
        window = self.window
        window.resize(1050, 650)
        panel = window.panels[0]
        panel.select_channels([0, 1])
        self.app.processEvents()
        self.assertFalse(panel.bar_center.isVisible())
        panel.menu_actions[1].defaultWidget().findChildren(QtWidgets.QCheckBox)[1].click()
        self.app.processEvents()
        self.assertTrue(panel.bar_center.isVisible())
        self.assertLess(panel.time_scale.geometry().right(), panel.bar_center.geometry().left())
        self.assertLess(panel.bar_center.geometry().right(), panel.time_slider.geometry().left())
        self.assertEqual(panel.max_btn.toolTip(), "全屏")
        self.assertEqual(panel.auto_y.text(), "AUTO")
        self.assertIn(panel.fit_btn, panel.auto_y.actions())
        for button in (panel.new_btn, panel.max_btn, panel.close_btn):
            self.assertEqual(button.size(), panel.new_btn.size())
            self.assertEqual(button.iconSize(), QtCore.QSize(16, 16))
            self.assertFalse(button.icon().isNull())

    def test_compact_display_controls_and_dragging(self):
        window = self.window
        controls = (window.window_spin, window.history_spin, window.cursor_settings_btn)
        for detail in (window.snap_cb, window.snap_spin, window.snap_mode_combo):
            self.assertTrue(detail.isHidden())
        scroll = window.left_scroll
        for width, height in ((640, 360), (768, 432), (1024, 600)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                self.app.processEvents()
                for upper, lower in zip(controls, controls[1:]):
                    self.assertLess(upper.geometry().bottom(), lower.geometry().top())
                    self.assertGreaterEqual(upper.height(), upper.sizeHint().height())
                self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
                scroll.ensureWidgetVisible(window.cursor_settings_btn, 0, 0)
                button_top = window.cursor_settings_btn.mapTo(scroll.viewport(), QtCore.QPoint())
                self.assertGreaterEqual(button_top.y(), 0)
                self.assertLessEqual(button_top.y() + window.cursor_settings_btn.height(), scroll.viewport().height())

        window.resize(1480, 910)
        self.app.processEvents()
        ws = window.workspaces[window.current_workspace]
        splitter = ws["splitter"]
        for split in (splitter, splitter.widget(0)):
            handle = split.handle(1)
            before = split.sizes()
            start = handle.rect().center()
            step = QtCore.QPoint(0, -60) if split is splitter else QtCore.QPoint(-60, 0)
            left = QtCore.Qt.MouseButton.LeftButton
            none = QtCore.Qt.MouseButton.NoButton
            for event_type, point, button, buttons in (
                (QtCore.QEvent.Type.MouseButtonPress, start, left, left),
                (QtCore.QEvent.Type.MouseMove, start + step, none, left),
                (QtCore.QEvent.Type.MouseButtonRelease, start, left, none),
            ):
                event = QtGui.QMouseEvent(
                    event_type, QtCore.QPointF(point), QtCore.QPointF(handle.mapToGlobal(point)),
                    button, buttons, QtCore.Qt.KeyboardModifier.NoModifier,
                )
                QtWidgets.QApplication.sendEvent(handle, event)
            self.assertNotEqual(split.sizes(), before)
        self.assertNotIn("bottom_handle", ws)
        self.assertEqual(ws["host"].minimumHeight(), 0)

        panel = window.panels[0]
        panel.select_channels([0])
        mime = QtCore.QMimeData()
        mime.setData(CHANNEL_MIME, b"2")
        point = QtCore.QPoint(10, 10)
        args = (QtCore.Qt.DropAction.CopyAction, mime,
                QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
        enter = QtGui.QDragEnterEvent(point, *args)
        QtWidgets.QApplication.sendEvent(panel, enter)
        self.assertTrue(enter.isAccepted())
        drop = QtGui.QDropEvent(QtCore.QPointF(point), *args)
        QtWidgets.QApplication.sendEvent(panel, drop)
        self.assertTrue(drop.isAccepted())
        self.assertIn(2, panel.channel_indices)
        window._toggle_maximize(panel)
        self.app.processEvents()
        self.assertTrue(panel.isVisible())
        self.assertFalse(window.panels[1].isVisible())
        window._toggle_maximize(panel)
        self.app.processEvents()
        self.assertTrue(window.panels[1].isVisible())

    def test_demo_record_button_and_selected_region(self):
        window = self.window
        recording = Path(self.tmp.name) / "recorded.csv"
        selected = Path(self.tmp.name) / "selected.csv"
        window._csv_path = lambda _: str(recording)
        window._start_demo()
        try:
            self.assertTrue(window.record_btn.isEnabled())
            window.record_btn.click()
            QtTest.QTest.qWait(140)
            window.record_btn.click()
            self._wait_for_csv()
            with recording.open(encoding="utf-8-sig", newline="") as file:
                rows = list(csv.reader(file))
            self.assertGreater(len(rows), 20)
            self.assertEqual(rows[0], ["time_s", *window.channel_names[:18]])
            self.assertTrue(all(len(row) == len(rows[0]) for row in rows))
        finally:
            window._stop_source()
        panel = window.panels[0]
        all_ts, _ = window.buffer.export()
        t0, t1 = all_ts[5], all_ts[15]
        panel.region.setRegion((t0, t1))
        panel.region.show()
        window._csv_path = lambda _: str(selected)
        window._export_region(panel)
        self.assertIsNotNone(window.csv_job, window.statusBar().currentMessage())
        self._wait_for_csv()
        with selected.open(encoding="utf-8-sig", newline="") as file:
            times = [float(row["time_s"]) for row in csv.DictReader(file)]
        ts, _ = window.buffer.snapshot_range(t0, t1)
        np.testing.assert_array_equal(times, ts)
        self.assertFalse(window._tick_error)

    def test_recording_pause_freeze_and_disconnect(self):
        window = self.window
        path = Path(self.tmp.name) / "disconnect.csv"
        window._csv_path = lambda _: str(path)
        window._start_demo()
        window.record_btn.click()
        window.pause_btn.setChecked(True)
        QtTest.QTest.qWait(100)
        window.rx_pause_btn.setChecked(True)
        QtTest.QTest.qWait(60)
        frames = window.worker.frames
        self.assertGreater(frames, 0)
        QtTest.QTest.qWait(60)
        self.assertEqual(window.worker.frames, frames)
        window._stop_source()
        self._wait_for_csv()
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = len(list(csv.reader(file))) - 1
        self.assertGreater(rows, 0)
        self.assertLessEqual(rows, frames)

    def _wait_for_csv(self):
        deadline = time.monotonic() + 5
        while self.window.csv_job is not None and time.monotonic() < deadline:
            QtTest.QTest.qWait(20)
        self.assertIsNone(self.window.csv_job)


if __name__ == "__main__":
    unittest.main()
