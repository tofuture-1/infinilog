import csv
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from tests import test_infinilog as fixture
from infinilog import PANEL_MIME, ChannelBuffer, MainWindow, QtCore, QtGui, np
from app.can.can_panel import frame_seconds
from app.can.dm_can_native import Frame, decode_frame


class V12Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.WindowTests.setUpClass()

    def setUp(self):
        context = fixture.WindowTests()
        self.addCleanup(context.doCleanups)
        context.setUp()
        self.window, self.app = context.window, context.app
        self.directory = Path(context.tmp.name)

    def test_ai_view_and_extensions(self):
        w = self.window
        apply = w._apply_ai_control
        apply("navigate", {"page": "extensions"})
        self.assertEqual(w.sidebar.currentIndex(), 5)
        apply("set_extension", {"id": "midnight", "enabled": True})
        self.assertEqual(w.theme, "ext-midnight")
        apply("set_extension", {"id": "dm-feedback", "enabled": True})
        self.assertTrue(w.can_panel.decoder)
        self.assertTrue(all(x["active"] for x in apply("get_state", {})["extensions"]))
        apply("set_view", {"freeze": True, "snap": True, "follow_all": False})
        self.assertTrue(w.pause_btn.isChecked())
        self.assertTrue(apply("set_plot", {"index": 0, "auto_y": True})["auto_y"])
        self.assertEqual(apply("add_component", {"kind": "value"})["kind"], "value")
        apply("add_marker", {"time_s": 1, "label": "peak"})
        self.assertEqual(w.markers[-1]["label"], "peak")
        w.can_panel.total = 4
        with self.assertRaises(ValueError):
            apply("can_capture", {"action": "start", "index": 0})
        self.assertEqual(w.can_panel.total, 4)
        apply("start_demo", {})
        path = Path(apply("record_csv", {"action": "start"})["path"])
        import time
        time.sleep(.15)
        apply("record_csv", {"action": "stop"})
        w.ai_recording.join(3)
        self.assertTrue(path.exists())
        self.assertGreater(w.ai_recording.rows, 0)
        apply("disconnect", {})

    def test_bus_sources_and_categories(self):
        w = self.window
        w.buffer.load(np.arange(6.), np.ones((18, 6)))
        collected = w.data_bus.collect({"serial": (0, 5, 3), "can": ("/can/summary", {})})
        self.assertEqual(len(collected["sources"]["serial"][0]), 3)
        self.assertIn("groups", collected["sources"]["can"])
        panel = w.extension_panel
        panel.status.setCurrentIndex(panel.status.findData("online"))
        self.assertEqual(panel.key(), "lagoon")
        panel.status.setCurrentIndex(0)
        panel.category.setCurrentIndex(panel.category.findData("decoder"))
        self.assertEqual(panel.key(), "dm-feedback")

    def test_quick_actions(self):
        w = self.window
        for width in (1100, 620):
            w.resize(width, 640)
            self.app.processEvents()
            self.assertFalse(hasattr(w, "appearance_btn"))
            w.plugins_btn.click()
            self.assertEqual(w.sidebar.currentIndex(), 5)
            self.assertGreaterEqual(w.extension_panel.items.count(), 2)
            w.extension_panel.select("@jade")
            w.extension_panel.activate.click()
            self.assertEqual(w.theme, "jade")

    def test_distinct_views_read_only_their_own_channels(self):
        w = self.window
        w._preset(2, "Two views")
        self.app.processEvents()
        w.buffer.load(np.arange(100.), np.ones((18, 100)))
        w._set_sync_x(False)
        for index, panel in enumerate(w.panels):
            panel.set_time_view(index * 10, index * 10 + 5)
        w.plot_snapshots.clear()
        with patch.object(w.buffer, "snapshot_range", wraps=w.buffer.snapshot_range) as read:
            w._update_plots_from_buffer()
            self.assertEqual(read.call_count, 2)
            for call, panel in zip(read.call_args_list, w.panels):
                self.assertEqual(set(call.kwargs["channels"]), panel.line_channels)

    def test_presets_and_analysis_jump(self):
        w = self.window
        previous = list(w.panels)
        w._preset(4, "Grid")
        self.assertEqual(len(w.panels), 4)
        self.assertTrue(all(p in w._all_panels() for p in previous))
        w.buffer.load(np.arange(10.), np.ones((18, 10)))
        w._apply_ai_control("publish_analysis", {"title": "Test", "summary": "Signal",
                            "range_s": [1, 6], "anomalies_s": [2, 3, 3]})
        w._jump_analysis()
        w._jump_analysis()
        self.assertEqual([item["t"] for item in w.markers if item["label"].startswith("AI")], [2, 3])
        np.testing.assert_allclose(w.panels[0].plot.viewRange()[0], [1, 6])
        with self.assertRaises(ValueError):
            w._apply_ai_control("publish_analysis", {"title": "", "summary": "", "range_s": [3, 2]})

    def test_replay_seek_and_pause(self):
        from app.ui.csv_replay import ReplayDialog
        path = self.directory / "trace.csv"
        path.write_text("time_s,a,b\n0,1,2\n1,,3\n2,4,5\n", encoding="utf-8-sig")
        dialog = ReplayDialog(self.window, path, self.window._channel_colors())
        self.addCleanup(dialog.close)
        dialog.loader.join(5)
        dialog._poll()
        self.assertFalse(dialog.error)
        dialog.position.setValue(1)
        dialog.channel.setCurrentIndex(1)
        self.assertEqual(dialog.curve.getData()[1][-1], 3)
        dialog.play.click()
        dialog.speed.setCurrentIndex(5)
        dialog.last_tick -= 0.05
        dialog._advance()
        self.assertGreater(dialog.current, 1.3)
        dialog.play.click()
        self.assertFalse(dialog.timer.isActive())
        dialog.seek(100)
        self.assertEqual(dialog.current, 2)
        self.assertIsNone(self.window.worker)

    def test_recording_warns_without_stopping(self):
        from app.core.recording import CsvExport
        job = CsvExport(self.directory / "record.csv", ["value"])
        with patch("app.core.recording.shutil.disk_usage") as usage:
            usage.return_value.free = 1024
            job._check_space(self.directory)
            self.assertTrue(job.warning)
            usage.return_value.free = 1024 ** 3
            job._check_space(self.directory)
            self.assertFalse(job.warning)
        job._pending_rows = 40000
        self.assertTrue(job.warning)
        self.assertFalse(job.stopping.is_set())

    def test_guide_fits_content_and_keeps_navigation_visible(self):
        window = self.window
        window.resize(640, 410)
        window.show()
        window._show_tutorial()
        guide = window.workbench_guide
        self.app.processEvents()
        guide.body.setPlainText("Short")
        guide._reposition()
        self.app.processEvents()
        compact = guide.card.height()
        self.assertEqual(guide.body.verticalScrollBar().maximum(), 0)
        guide.body.setPlainText("Long text\n" * 100)
        guide._reposition()
        self.app.processEvents()
        self.assertGreater(guide.card.height(), compact)
        self.assertGreater(guide.body.verticalScrollBar().maximum(), 0)
        self.assertTrue(guide.rect().contains(guide.card.geometry()))
        self.assertTrue(guide.card.rect().contains(guide.next_button.geometry()))
        guide._finish(False)

    def test_waveform_format_palette_and_swap(self):
        window = self.window
        self.assertEqual(len(set(window.channel_palette)), 32)
        def select_preset(dialog):
            from PySide6.QtWidgets import QToolButton
            buttons = dialog.findChildren(QToolButton)
            self.assertEqual(len(buttons), 32)
            buttons[5].click()
            return 1

        with patch("infinilog.QtWidgets.QDialog.exec", select_preset):
            window.rows[0].swatch.click()
        from infinilog import COLORS
        self.assertEqual(window.channel_palette[0], COLORS[5])
        first, second = window.panels[:2]
        axis = first.plot.getAxis("left")
        self.assertEqual(axis.tickStrings([0.001, 0.002], 1, 0.001), ["0.001", "0.002"])
        for axis in (axis, first.plot.getAxis("bottom"), window.can_panel.load_chart.getAxis("left")):
            self.assertEqual(axis.tickStrings([1e-8, 2e-8], 1, 1e-8), ["0.00000001", "0.00000002"])
            self.assertEqual(axis.tickStrings([-5e5, -0., 1e6, 1.5e6], 1, 5e5),
                             ["-500000", "0", "1000000", "1500000"])
            self.assertEqual(axis.tickStrings([1e-14, 1e8], 1, 0), ["0.00000000000001", "100000000"])
        mime = QtCore.QMimeData()
        mime.setData(PANEL_MIME, b"1")

        class PanelDrop(QtGui.QDropEvent):
            def source(self):
                return first

        event = PanelDrop(QtCore.QPointF(10, 10), QtCore.Qt.DropAction.MoveAction, mime,
                          QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
        second.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(window.panels[:2], [second, first])

    def test_bars_end_labels_sync_and_clear(self):
        window = self.window
        first, second = window.panels[:2]
        window._rebuild_channels(18)
        first.select_channels([0, 1])
        first.plot.setYRange(-10, 10, padding=0)
        data = np.zeros((18, 2))
        data[0], data[1] = [1, 2], [2, 1]
        first._update_readouts(1, data[:, :1], window.channel_visible)
        ordering = [first.readout_items[i].pos() for i in (0, 1)]
        first._update_readouts(2, data, window.channel_visible)
        self.assertEqual(ordering, [first.readout_items[i].pos() for i in (0, 1)])
        first.bar_channels = set(first.channel_indices)
        first.update_bars(data[:, -1], window.channel_visible, (-0.5, 1.5))
        self.assertEqual(first.bars.opts["height"], [2.0, 1.0])
        window.sync_action.setChecked(True)
        first.set_time_view(0, 2)
        self.assertEqual(first.plot.viewRange()[0], second.plot.viewRange()[0])
        window.buffer.load(np.array([2.0, 3.0]), data)
        window._follow_all()
        self.assertTrue(first.follow.isChecked() and second.follow.isChecked())
        self.assertEqual(first.plot.viewRange()[0], second.plot.viewRange()[0])
        self.assertAlmostEqual(first.plot.viewRange()[0][1], 3)
        with patch.object(window, "_ack_clear", return_value=True):
            window._clear_data()
        self.assertEqual(window.buffer.count, 0)
        self.assertEqual(first.channel_indices, {0, 1})

    def test_exact_snap_after_ring_wrap(self):
        buffer = ChannelBuffer(capacity=4)
        for i in range(8):
            buffer.append(np.array([i, i * 2]), float(i))
        timestamp, values = buffer.nearest_sample(5.7, 4, 7)
        self.assertEqual(timestamp, 6)
        np.testing.assert_array_equal(values[:2], [6, 12])
        self.assertIsNone(buffer.nearest_sample(1, 0, 3))

    def test_templates_history_and_unrecorded_csv(self):
        window = self.window
        for kind in ("channels", "workspaces"):
            payload = json.loads(json.dumps(window._template_payload(kind)))
            window._apply_template(kind, payload)
            self.assertEqual(window._template_payload(kind), payload)
        history_path = Path(window.history_path)
        self.addCleanup(history_path.unlink, missing_ok=True)
        self.addCleanup(Path(str(history_path) + ".bak.npz").unlink, missing_ok=True)
        self.addCleanup(Path(str(history_path) + ".recovery.npz").unlink, missing_ok=True)
        window.save_history_enabled = True
        window.buffer.load(np.array([5.0, 6.0]), np.ones((18, 2)))
        config_path, settings = window.config_path, window.qsettings
        window.close()
        window = MainWindow(config_path)
        window.qsettings = settings
        self.addCleanup(window.close)
        self.assertEqual(window.buffer.count, 2)
        output = self.directory / "buffer.csv"
        with patch.object(window, "_csv_path", return_value=str(output)):
            window._export_history_csv()
        job = window.csv_job
        job.join(5)
        self.assertFalse(job.is_alive())
        self.assertFalse(job.error)
        with output.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(len(list(csv.reader(stream))), 3)

    def test_native_frame_to_visible_can_table(self):
        frames = []
        for flags in (0x80, 0xF5):
            frame = Frame()
            frame.flags = flags
            frame.identifier = 0x123
            frame.timestamp = 42
            frame.payload[:] = bytes(range(64))
            frames.append(decode_frame(frame))
        window = self.window
        page = window.can_panel
        with patch.object(page, "discover") as discover:
            window.workbench_tabs.setCurrentIndex(1)
        discover.assert_called_once()
        page._handle_message({"devices": 1})
        with patch.object(page, "_start_helper") as start:
            page._toggle()
            start.assert_called_once_with("capture", 0)
        page._handle_message({"opened": [1000000, 5000000, True]})
        page._handle_message({"frames": frames, "dropped": 0})
        page._refresh()
        self.assertEqual(page.total, 2)
        self.assertEqual(page.model.index(1,4).data(),"FD BRS")
        self.assertEqual(page.model.index(1,7).data(),64)
        for i in range(100003):
            page.add_frame(frames[(i+1)%2])
        page._refresh()
        self.assertEqual(page.model.rowCount(),100000)
        self.assertEqual(page.model.index(0,0).data(),6)
        self.assertEqual(page.model.index(99999,0).data(),100005)
        self.assertEqual(page.model.index(999,0).data(QtCore.Qt.ItemDataRole.TextAlignmentRole),QtCore.Qt.AlignmentFlag.AlignCenter)
        self.assertEqual(len(bytes.fromhex(page.frames[-1]["data"])), 64)
        self.assertGreater(frame_seconds(page.frames[-1], 1000000, 5000000), 0)

        from app.can.can_panel import export_csv
        import tempfile
        page.set_filter(4, "FD BRS")
        page.set_filter(7, 64)
        self.assertEqual(page.model.rowCount(), 50000)
        page.set_filter(5, 0)
        self.assertEqual(page.model.rowCount(), 0)
        page.set_filter(5, 0x123)
        page.add_frame(frames[0])
        page.add_frame(frames[0])
        page._refresh()
        self.assertEqual(page.model.rows[0]["seq"], 9)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frames.csv"
            export_csv(path, page.model.labels, page.model.rows[:3])
            with path.open(encoding="utf-8-sig", newline="") as f:
                lines = list(csv.reader(f))
            self.assertEqual(len(lines), 4)
            self.assertEqual(lines[1][0:1] + lines[1][4:6], ["9", "FD BRS", "0x123"])
        page.set_filter(None)
        page.pages.setCurrentIndex(1)
        page._refresh()
        self.assertTrue(len(page.load_chart.line.getData()[0]))
        page._clear()
        page._refresh()
        self.assertEqual(page.model.rowCount(), 0)

    def test_workbench_terminal_and_filter(self):
        from types import SimpleNamespace
        import time

        window = self.window
        window.resize(1250, 780)
        window._rebuild_channels(1)
        self.app.processEvents()
        self.assertTrue(window.right_sidebar.isVisible())
        self.assertEqual(window.rows[0].y(), 0)
        self.assertEqual(window.rows[0].swatch.size(), QtCore.QSize(11, 11))
        window.resize(640, 500)
        self.app.processEvents()
        self.assertTrue(window.right_sidebar.isHidden())
        window.channel_panel_btn.click()
        self.assertTrue(window.right_sidebar.isVisible())
        window.markers_btn.click()
        self.assertIs(window.sidebar.currentWidget(), window.marker_page)
        window.workbench_tabs.setCurrentIndex(1)
        window.connection_btn.click()
        self.assertTrue(window.right_sidebar.isVisible())
        self.assertEqual(window.center_pages.currentIndex(), 1)
        window.ai_btn.click()
        self.assertEqual(window.center_pages.currentIndex(), 1)
        self.assertEqual(window.bottom_tabs.count(), 2)
        window.raw_segments.append((time.time() - 1, b"rx"))
        window.terminal_tx.append((time.time(), "AI TX", b"tx"))
        window._update_raw_view()
        self.assertIn("[RX]", window.raw_edit.toPlainText())
        self.assertIn("[AI TX]", window.raw_edit.toPlainText())
        ports = [SimpleNamespace(device="COM1", description="Bluetooth", vid=None, pid=None),
                 SimpleNamespace(device="COM3", description="USB", vid=1, pid=2)]
        with patch("infinilog.list_ports.comports", return_value=ports):
            window.all_ports.setChecked(False)
            window._refresh_ports()
            self.assertEqual(window.port_combo.count(), 1)
            self.assertEqual(window.port_combo.currentData(), "COM3")
            window.all_ports.setChecked(True)
            self.assertEqual(window.port_combo.count(), 2)

    def test_v13_chart_slots_and_follow(self):
        window = self.window
        first, second = window.panels[:2]
        window._rebuild_channels(18)
        first.select_channels([1, 8])
        first.bar_channels = set(first.channel_indices)
        first.bar_center.setValue(3.5)
        values = np.zeros(18)
        values[1], values[8] = -1, 7
        first.update_bars(values, window.channel_visible, (-0.5, 1.5))
        self.assertEqual(first.bars.opts["x"], [0, 1])
        self.assertEqual(first.bars.opts["height"], [-4.5, 3.5])
        self.assertEqual(first.to_dict()["bar_center"], 3.5)
        self.assertEqual(first.bar_labels[1].pos().x(), 1)
        window.sync_action.setChecked(True)
        first.time_scale.setValue(1.375)
        second.follow.click()
        window._follow_all()
        self.assertTrue(first.follow.isChecked() and second.follow.isChecked())
        self.assertAlmostEqual(first.follow_width, second.follow_width)

    def test_v13_follow_repeatedly_and_log_failure(self):
        window = self.window
        first, second = window.panels[:2]
        window.buffer.load(np.array([1.0, 2.0, 3.0]), np.ones((18, 3)))
        window.sync_action.setChecked(True)
        first.set_time_view(1.0, 2.0)
        for _ in range(20):
            first.follow.click()
            window._tick()
            self.assertEqual(first.follow.isChecked(), second.follow.isChecked())
            self.assertTrue(np.all(np.isfinite(first.plot.viewRange()[0])))
        log = self.directory / "fault.log"
        with patch("infinilog.CRASH_LOG", str(log)), patch.object(
            window, "_tick_impl", side_effect=RuntimeError("simulated refresh error")
        ):
            window._tick()
        self.assertIn("simulated refresh error", log.read_text(encoding="utf-8"))
        self.assertIn("Plot refresh", log.read_text(encoding="utf-8"))

    def test_mixed_bars_use_latest_sample_at_window_edge(self):
        window = self.window
        first = window.panels[0]
        window._rebuild_channels(18)
        first.select_channels([0, 2])
        from PySide6.QtWidgets import QCheckBox
        line, bars = first.menu_actions[2].defaultWidget().findChildren(QCheckBox)
        self.assertTrue(line.isChecked())
        self.assertFalse(bars.isChecked())
        first.menu_actions[0].defaultWidget().findChildren(QCheckBox)[1].click()
        bars.click()
        line.click()
        self.assertFalse(first.fit_btn.icon().isNull())
        self.assertFalse(first.max_btn.icon().isNull())
        self.assertNotIn(2, first.line_channels)
        self.assertIn(2, first.bar_channels)
        data = np.zeros((18, 4))
        data[0], data[2] = [1, 3, 10, 20], [2, 4, 11, 21]
        window.buffer.load(np.array([1., 2., 3., 4.]), data)
        first.set_time_view(0.5, 2.8)
        window._update_plots_from_buffer()
        self.assertEqual(first.bars.opts["height"], [3, 4])
        self.assertTrue(first.curves[0].isVisible())
        self.assertAlmostEqual(first.plot.viewRange()[0][1], 2.8)
        first.set_time_view(1., 3.1)
        window._update_plots_from_buffer()
        self.assertEqual(first.bars.opts["height"], [10, 11])
        self.assertEqual(first.to_dict()["line_channels"], [0])
        self.assertEqual(first.to_dict()["bar_channels"], [0, 2])

    def test_batch_capture_and_checkpoint_recovery(self):
        buffer = ChannelBuffer(capacity=5)
        buffer.append_batch(np.arange(8).reshape(4, 2), np.arange(4, dtype=float))
        buffer.append_batch(np.arange(8, 16).reshape(4, 2), np.arange(4, 8, dtype=float))
        ts, data = buffer.export()
        np.testing.assert_array_equal(ts, [3, 4, 5, 6, 7])
        np.testing.assert_array_equal(data[0], [6, 8, 10, 12, 14])
        window = self.window
        window.save_history_enabled = True
        window.buffer.load(ts, data)
        self.addCleanup(lambda: Path(window.history_path).unlink(missing_ok=True))
        self.addCleanup(lambda: Path(window.history_path + ".recovery.npz").unlink(missing_ok=True))
        window._checkpoint_history()
        window._checkpoint_thread.join()
        window.buffer.reset()
        window._load_history_file()
        np.testing.assert_array_equal(window.buffer.export()[0], ts)
        window._remove_history_file()
        self.assertFalse(Path(window.history_path + ".recovery.npz").exists())

    def test_disabling_recorder_mid_batch_keeps_capture(self):
        from infinilog import SerialWorker

        buffer = ChannelBuffer(capacity=8)
        worker = SerialWorker(buffer, "unused", 115200, "JustFloat", sample_rate=1000)
        written = []

        class Recorder:
            def append_batch(self, records):
                for timestamp, frame in records:
                    written.append((timestamp, frame[0]))
                    worker.recorder = None

        worker.recorder = Recorder()
        worker._append_batch([np.array([value], dtype=np.float32) for value in range(4)], 0.004)
        self.assertEqual(worker.frames, 4)
        self.assertEqual([value for _, value in written], [0, 1, 2, 3])
        np.testing.assert_array_equal(buffer.export()[1][0], [0, 1, 2, 3])

    def test_v13_shortcut_marker_and_onboarding(self):
        from infinilog import GUIDE, HelpDialog

        window = self.window
        panel = window.panels[0]
        view = panel.plot.getViewBox()
        point = panel.plot.mapFromScene(view.sceneBoundingRect().center())
        initial = len(window.markers)
        fixture.QtTest.QTest.mouseClick(panel.plot.viewport(), QtCore.Qt.MouseButton.LeftButton,
                                       QtCore.Qt.KeyboardModifier.ControlModifier, point)
        self.assertEqual(len(window.markers), initial + 1)
        self.assertTrue(window.rows[0].edit.isReadOnly())
        window._install_shortcuts()
        self.assertEqual(len(window._shortcuts), 4)
        manual = HelpDialog(window)
        self.assertGreater(manual.width(), 620)
        window._show_tutorial()
        guide = window.workbench_guide
        self.app.processEvents()
        self.assertEqual(guide.target, window.left_scroll)
        guide.next_button.click()
        self.app.processEvents()
        self.assertEqual(guide.target, window.workbench_tabs)
        for _ in range(len(GUIDE) - 2):
            guide.next_button.click()
        self.assertIs(guide.target, window.help_btn)
        guide.next_button.click()
        self.assertIsNone(window.workbench_guide)
        self.assertTrue(window.tutorial_seen)
        self.assertTrue(window._save_now())
        self.assertTrue(json.loads(Path(window.config_path).read_text(encoding="utf-8"))["tutorial_seen"])

    def test_ai_control_http_approval_audit_and_analysis(self):
        window = self.window
        window._toggle_ai()
        bridge = window.read_api
        if bridge is None:
            self.skipTest("Local sockets unavailable")
        root = bridge.url.rsplit("/", 1)[0]
        headers = {"Authorization": "Bearer " + bridge.token, "Content-Type": "application/json"}

        opener = build_opener(ProxyHandler({}))

        def call(path, body=None):
            request = Request(root + path, headers=headers, data=json.dumps(body).encode() if body else None)
            with opener.open(request, timeout=1) as response:
                return json.load(response)

        command = {"tool": "set_serial", "args": {"baud": 57600, "protocol": "FireWater", "data_bits": 7}}
        try:
            self.assertFalse(call("/tools")["control_enabled"])
        except fixture.URLError as error:
            if getattr(error.reason, "winerror", None) == 10013:
                self.skipTest("Loopback sockets are disabled in this execution sandbox")
            raise
        with self.assertRaises(fixture.HTTPError) as error:
            call("/control", command)
        self.assertEqual(error.exception.code, 403)
        first = next(iter(window.ai_groups))
        first.setChecked(True)
        self.assertIn("set_view", call("/context")["allowed_tools"])
        with self.assertRaises(fixture.HTTPError) as denied:
            call("/control", command)
        self.assertEqual(denied.exception.code, 403)
        ticket = call("/control", {"tool": "set_view", "args": {"freeze": True}})
        first.setChecked(False)
        window._poll_ai()
        self.assertEqual(call(ticket["result"])["status"], "cancelled")
        window.ai_control.click()
        self.assertIn("set_serial", call("/context")["tools"])
        window._set_ai_control(True)
        abandoned = call("/control", command)
        window._set_ai_control(False)
        window._set_ai_control(True)
        window._poll_ai()
        self.assertEqual(call(abandoned["result"])["status"], "cancelled")
        for body in (command, {"tool": "publish_analysis", "args": {"title": "Example", "summary": "Measured",
                                                                     "metrics": {"max": 9}}}):
            request = call("/control", body)
            window._poll_ai()
            self.assertEqual(call(request["result"])["status"], "done")
        self.assertEqual(window.baud_combo.currentText(), "57600")
        self.assertEqual(window.databits_combo.currentData(), 7)
        self.assertIn("Example", window.ai_analysis.toPlainText())
        self.assertGreaterEqual(window.ai_list.count(), 3)

    def test_inspection_without_stopping_capture(self):
        w = self.window
        page = w.can_panel
        with patch.object(page, "discover"):
            w.workbench_tabs.setCurrentIndex(1)
        frame = decode_frame(Frame())
        page.add_frame(frame)
        page._refresh()
        page._inspect(page.model.index(0, 0))
        page.add_frame(frame)
        page._refresh()
        self.assertEqual(page.model.rowCount(), 1)
        self.assertEqual(page.read_can("/can/status", {})["total"], 2)
        self.assertIn("#1", page.detail.toPlainText())
        page._latest()
        self.assertEqual(page.model.rowCount(), 2)
        w.raw_mode.setCurrentIndex(w.raw_mode.findData("ASCII"))
        w.raw_segments.append((1., b"hello"))
        w._update_raw_view()
        w._open_find()
        w.terminal_search.setText("hello")
        w._find_next()
        self.assertEqual(w.raw_edit.textCursor().selectedText(), "hello")
        w.raw_segments.append((2., b" world"))
        w._update_raw_view()
        self.assertNotIn("world", w.raw_edit.toPlainText())
        w._close_find()
        self.assertIn("world", w.raw_edit.toPlainText())

    def test_can_plugin_and_summary(self):
        w = self.window
        page = w.can_panel
        with patch.object(page, "discover"):
            w.workbench_tabs.setCurrentIndex(1)
        page.pages.setCurrentIndex(2)
        page._dm_example()
        for i in range(2):
            page.add_frame(dict(decode_frame(Frame()), ts=10+i*.1, data="01 90 52 7F F8 00 19 15"))
        page._refresh()
        group = page.read_can("/can/summary", {})["groups"][0]
        self.assertEqual(group["delta_ms"], 100)
        self.assertEqual([s["value"] for s in group["signals"]], [0,1,36946,2047,2048,25,21])
        self.assertEqual(page.signal_table.rowCount(), 7)
        page._focus_group(0,0)
        self.assertEqual(page.model.filters, {3:False, 5:0})
        page._clear()
        self.assertFalse(page.read_can("/can/summary", {})["groups"])

    def test_concurrent_serial_can(self):
        w=self.window
        w._toggle_ai()
        api=w.read_api
        self.assertIsNotNone(api)
        root=api.url.rsplit("/",1)[0]
        def read(path):
            request=Request(root+path,headers={"Authorization":"Bearer "+api.token})
            with build_opener(ProxyHandler({})).open(request,timeout=3) as r:
                return json.load(r)
        page=w.can_panel
        page._handle_message({"devices":1})
        page._handle_message({"opened":[1000000,5000000,True]})
        from scripts.soak_capture import VirtualSerial, SerialWorker
        from PySide6.QtTest import QTest
        worker = SerialWorker(w.buffer, "virtual", 921600, "JustFloat", sample_rate=1000)
        w.worker = worker
        w._wire_source(worker)
        with patch("infinilog.serial.Serial", return_value=VirtualSerial(30000)):
            worker.start()
            try:
                for i in range(4):
                    previous = worker.frames
                    w.workbench_tabs.setCurrentIndex(i % 2)
                    page.add_frame(decode_frame(Frame()))
                    page._refresh()
                    QTest.qWait(180)
                    self.assertGreater(worker.frames, previous)
                    self.assertEqual(read("/can/status")["total"], i+1)
                    self.assertIn("/can/analysis", read("/tools")["read_endpoints"])
                    self.assertEqual(read("/can/analysis")["window"], i+1)
                    self.assertEqual(read("/can/frames?limit=1")["frames"][0]["seq"], i+1)
                    self.assertTrue(read("/samples?limit=1")["rows"])
            finally:
                worker.stop()
                worker.wait(3000)
                w.worker = None
        stream = read("/stream?source=serial&after=0&limit=5")
        self.assertEqual([x[1] for x in stream["items"]], list(range(5)))
        self.assertEqual(stream["missed"], 0)
        self.assertEqual(read("/stream?source=can&after=1")["cursor"], 4)
        self.assertEqual(read("/can/statistics")["ids"][0]["count"],4)
        self.assertIn("/control", read("/openapi.json")["paths"])
        import os
        from app.ai import ai_stdio
        with patch.dict(os.environ, INFINILOG_PORT=str(api.server.server_port), INFINILOG_TOKEN=api.token):
            tools = list(ai_stdio.tools())
            self.assertIn("read_context", {x["name"] for x in tools})
            self.assertEqual(ai_stdio.invoke("read_context", {})["can"]["total"], 4)
            self.assertTrue(ai_stdio.handle("tools/call", {"name": "disconnect"})["isError"])
        context = read("/context")
        self.assertEqual(context["can"]["groups"][0]["count"], 4)
        self.assertIn("rows", context)
        self.assertIn("tools", context)
        self.assertEqual(read("/can/summary")["groups"][0]["count"], 4)
        self.assertEqual(len(read("/can/frames?after=2&id=0")["frames"]),2)
        w._poll_ai()
        w._update_ai_preview()

if __name__ == "__main__":
    unittest.main()
