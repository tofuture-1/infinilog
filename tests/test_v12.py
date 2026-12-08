import csv
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from tests import test_infinilog as fixture
from infinilog import PANEL_MIME, ChannelBuffer, MainWindow, QtCore, QtGui, np
from can_panel import frame_seconds
from dm_can_native import Frame, decode_frame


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
        self.assertIn("e-", axis.tickStrings([1e-8], 1, 1e-8)[0])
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
        first.view_mode.setCurrentIndex(1)
        first.update_bars(data[:, -1], window.channel_visible)
        self.assertEqual(first.bars.opts["height"], [2.0, 1.0])
        first.view_mode.setCurrentIndex(0)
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
        self.assertEqual(page.table.item(0, 2).text(), "FD")
        self.assertEqual(len(bytes.fromhex(page.frames[-1]["data"])), 64)
        self.assertGreater(frame_seconds(page.frames[-1], 1000000, 5000000), 0)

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
        self.assertTrue(window.right_sidebar.isHidden())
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


if __name__ == "__main__":
    unittest.main()

