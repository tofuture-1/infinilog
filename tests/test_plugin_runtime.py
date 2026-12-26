import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from tests import test_infinilog as fixture
from infinilog import MainWindow, SettingsDialog
from app.plugins.extension_store import BUNDLED


class RuntimeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.WindowTests.setUpClass()

    def setUp(self):
        case = fixture.WindowTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.w = case.window
        self.path = Path(case.tmp.name)
        self.panel = self.w.extension_panel

    def test_settings_preview_and_apply(self):
        w = self.w
        old = w.theme
        d = SettingsDialog(w)
        d.theme_combo.setCurrentIndex(d.theme_combo.findData("ext-midnight"))
        self.assertEqual(w.active_skin, w.skins["ext-midnight"])
        d.reject()
        self.assertEqual(w.active_skin, w.skins[old])
        d = SettingsDialog(w)
        d.theme_combo.setCurrentIndex(d.theme_combo.findData("jade"))
        d._apply()
        self.assertTrue(w.extension_active("@jade"))
        self.panel.select("@studio")
        self.panel.activate.click()
        self.assertEqual(w.theme, "studio")

    def test_motion_disable_restores_binding_and_layout(self):
        w = self.w
        card = w._add_component("imu")
        card.title.setText("Chassis")
        card.bindings[:] = [3,2,1,0]
        ws = w._active_ws()
        before = w._workspace_state(ws)
        w._toggle_maximize(card)
        w.enable_extension(":motion", False)
        self.assertFalse(ws["maximized"].available)
        self.assertIsNone(w._add_component("accel"))
        self.assertEqual(w._workspace_state(ws), before)
        path = self.path / "restart.json"
        path.write_text(json.dumps(w._settings_snapshot()), encoding="utf8")
        reopened = MainWindow(str(path))
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.extension_active(":motion"))
        reopened.enable_extension(":motion", True)
        restored = reopened._active_ws()
        self.assertEqual(reopened._workspace_state(restored), before)
        self.assertIsNotNone(restored["panels"][-1].view)

    def test_new_meter_install_disable_uninstall(self):
        w, p = self.w, self.panel
        p.category.setCurrentIndex(p.category.findData("component"))
        p.status.setCurrentIndex(p.status.findData("online"))
        self.assertEqual(p.key(), "level-meter")
        item = w.extensions.available[p.key()]
        data = (BUNDLED/"level-meter.json").read_bytes()
        package = self.path/"example.ilog"
        package.write_text(json.dumps(dict(manifest=item, data=data.decode())), encoding="utf8")
        with patch("infinilog.QtWidgets.QFileDialog.getOpenFileName", return_value=(str(package),"")):
            p.local()
        self.assertFalse(w.extension_active("level-meter"))
        p.activate.click()
        card = w._add_component("meter:level-meter")
        card.bindings.append(0)
        card.refresh(.1, np.array([65.0]), w.buffer, None)
        self.assertEqual(card.meter.value, 65.)
        ws = w._active_ws()
        before = w._workspace_state(ws)
        changed = dict(json.loads(data), precision=2)
        blob = json.dumps(changed).encode()
        p.run("install", dict(item, version="1.1.0", sha256=hashlib.sha256(blob).hexdigest()), blob)
        self.assertEqual(ws["panels"][-1].meter.spec["precision"], 2)
        p.run("rollback")
        self.assertEqual(ws["panels"][-1].meter.spec["precision"], 1)
        p.run("remove")
        self.assertFalse(ws["panels"][-1].available)
        self.assertEqual(w._workspace_state(ws), before)
        p.run("install", item, data)
        p.activate.click()
        self.assertTrue(ws["panels"][-1].available)
        self.assertEqual(w._workspace_state(ws), before)

    def test_controls_disarm(self):
        w = self.w
        c = w._add_component("slider")
        c.arm.setEnabled(True)
        c.arm.setChecked(True)
        w.enable_extension(":controls", False)
        self.assertFalse(c.permission.is_set())
        w.enable_extension(":controls", True)
        self.assertFalse(w._active_ws()["panels"][-1].arm.isChecked())

    def test_can_chart_independent(self):
        w = self.w
        panel = w.can_panel
        panel.pages.setCurrentIndex(1)
        w.enable_extension(":can-load", False)
        self.assertFalse(panel.pages.isTabVisible(1))
        self.assertIsNone(panel.load_chart)
        from app.can.dm_can_native import Frame, decode_frame
        panel.add_frame(decode_frame(Frame()))
        panel._refresh()
        self.assertEqual(panel.read_can("/can/status",{})["total"], 1)
        w.enable_extension(":can-load", True)
        self.assertTrue(panel.pages.isTabVisible(1))
        self.assertIsNotNone(panel.load_chart)
        self.assertEqual(panel.total, 1)

    def test_can_adapter_packets_and_suspend(self):
        from app.can.dm_can_native import Frame, decode_frame, WIRE_PREFIX
        w, panel = self.w, self.w.can_panel
        adapter = panel.adapter
        frame = dict(decode_frame(Frame()), id=42)
        line = (WIRE_PREFIX + json.dumps(dict(frames=[frame], dropped=0)) + "\n").encode()
        adapter.feed(b"debug\n" + line[:6])
        self.assertEqual(panel.total, 0)
        adapter.feed(line[6:] + line)
        panel._refresh()
        self.assertEqual(panel.read_can("/can/summary", {})["groups"][0]["count"], 2)
        with patch.object(adapter, "operation", "capture"):
            for key in (":can", ":dm-can"):
                with self.assertRaises(ValueError):
                    w.enable_extension(key, False)
                self.assertTrue(w.extension_active(key))
        w.enable_extension(":dm-can", False)
        self.assertIsNone(panel.adapter)
        self.assertFalse(panel.toggle.isEnabled())
        self.assertTrue(panel.timer.isActive())
        w.workbench_tabs.setCurrentIndex(1)
        w.enable_extension(":can", False)
        self.assertEqual(w.workbench_tabs.count(), 1)
        self.assertEqual(w.center_pages.currentIndex(), 0)
        self.assertFalse(panel.timer.isActive())
        self.assertFalse(panel.read_can("/can/status", {})["enabled"])
        self.assertEqual(panel.read_can("/can/frames", {})["frames"][-1]["seq"], 2)
        w.enable_extension(":can", True)
        self.assertIsNone(panel.adapter)
        w.enable_extension(":dm-can", True)
        panel.adapter.feed(line)
        panel._refresh()
        self.assertEqual(panel.total, 3)
        self.assertEqual(w.data_bus.streams["can"].sequence, 3)
        self.assertEqual(w.center_pages.count(), 2)

    def test_can_legacy_config_and_restart(self):
        path = self.path / "can.json"
        path.write_text(json.dumps(dict(can_rates=[500000, 2000000], can_library="legacy.dll")), encoding="utf8")
        first = MainWindow(str(path))
        self.addCleanup(first.close)
        self.assertTrue(first.can_panel.mounted)
        first.enable_extension(":can", False)
        saved = self.path / "disabled.json"
        saved.write_text(json.dumps(first._settings_snapshot()), encoding="utf8")
        restored = MainWindow(str(saved))
        self.addCleanup(restored.close)
        self.assertEqual(restored.workbench_tabs.count(), 1)
        self.assertIsNone(restored.can_panel.adapter)
        restored.enable_extension(":can", True)
        self.assertEqual(restored.can_panel.adapter.library, "legacy.dll")
        self.assertEqual(restored.can_panel.rate_override, (500000, 2000000))
        self.assertTrue(restored.can_panel.timer.isActive())

    def test_device_clock_and_order(self):
        from app.core.acquisition import ChannelBuffer, SerialWorker
        w = self.w
        self.assertEqual(w.clock_channel.value(), 0)
        self.assertFalse(w.can_panel.device_order.isChecked())
        w.protocol_combo.setCurrentIndex(w.protocol_combo.findData("FireWater"))
        w.clock_channel.setValue(1)
        w.can_panel.device_order.setChecked(True)
        self.assertFalse(w.sample_rate_spin.isEnabled())
        cfg = w._settings_snapshot()
        self.assertTrue(cfg["can_device_order"])
        self.assertEqual(cfg["clock_channel_ms"], 1)
        rows = [dict(seq=i, device_ts=t) for i,t in enumerate([4,1,1,8])]
        self.assertEqual([r["seq"] for r in w.can_panel._ordered(rows, True)], [1,2,0,3])
        self.assertEqual(w.can_panel._ordered(rows, False)[0]["seq"], 0)
        worker = SerialWorker(ChannelBuffer(2,100), "test",115200,"FireWater",sample_rate=50,clock_channel=1)
        lines = [4294967176,4294967276,0,20,20,1,21]
        frames = worker.parser.feed(b"".join(f"D,{t},1\n".encode() for t in lines))
        worker._append_batch(frames, 0.001)
        times,_ = worker.buffer.snapshot_range(0,1)
        self.assertTrue(np.all(np.diff(times)>0))
        np.testing.assert_allclose(np.diff(times)[[0,1,2,5]], [.1,.02,.02,.02])

    def test_unexpected_adapter_channel_preserved(self):
        import ctypes
        from queue import Queue
        from app.can.dm_can_native import DMCan, Frame
        driver = DMCan.__new__(DMCan)
        driver.channel, driver.frames = 0, Queue()
        f = Frame()
        f.channel, f.flags = 156, 2
        driver._receive(None, ctypes.pointer(f))
        panel = self.w.can_panel
        panel.add_frame(driver.frames.get_nowait())
        panel.set_filter(6, "anomaly")
        self.assertEqual(len(panel.filtered), 1)
        self.assertTrue(panel.frames[0]["direction"])
        self.assertEqual(panel.snapshot[0]["anomalies"], 1)
        self.assertFalse(panel.ids)
        self.assertFalse(panel.load)
        panel.set_filter(6, True)
        self.assertFalse(panel.filtered)

    def test_can_id_bounds(self):
        import ctypes
        from queue import Queue
        from app.can.dm_can_native import DMCan, Frame
        driver = DMCan.__new__(DMCan)
        driver.channel, driver.frames = 0, Queue()
        f = Frame()
        for ident, invalid in [(2047,False),(2048,True),(0x1000080,True),(0x41000080,False)]:
            f.identifier = ident
            driver._receive(None, ctypes.pointer(f))
            self.assertEqual("anomaly" in driver.frames.get_nowait(), invalid)

    def test_library_single_highlight_and_search_restore(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from app.ui.components import Library
        from app.plugins.plugin_tile import PluginTile

        view = self.w.findChild(Library)
        self.assertIsInstance(view.itemDelegate(), PluginTile)
        self.assertIsInstance(self.panel.items.itemDelegate(), PluginTile)
        self.assertEqual(view.selectionMode(), QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        slider = next(view.item(i) for i in range(view.count()) if view.item(i).data(256) == "slider")
        view.setCurrentItem(slider)
        self.w.refresh_library()
        search = view.parentWidget().findChild(QtWidgets.QLineEdit)
        search.setText("IMU")
        self.assertEqual(view.count(), 1)
        search.clear()
        self.assertEqual([item.data(256) for item in view.selectedItems()], ["slider"])

        def render(state):
            opt = QtWidgets.QStyleOptionViewItem()
            opt.initFrom(view)
            opt.rect = QtCore.QRect(0, 0, 260, 60)
            opt.state = state
            img = QtGui.QImage(260, 60, QtGui.QImage.Format.Format_ARGB32)
            img.fill(QtCore.Qt.GlobalColor.transparent)
            painter = QtGui.QPainter(img)
            try:
                view.itemDelegate().paint(painter, opt, view.currentIndex())
            finally:
                painter.end()
            return img

        flags = QtWidgets.QStyle.StateFlag
        normal = render(flags.State_None)
        hovered = render(flags.State_MouseOver)
        chosen = render(flags.State_Selected)
        # Compare the top outline with a small allowance for antialiasing.
        accent = QtGui.QColor(self.w.active_skin[0])
        def distance(image):
            return min(sum(abs(x-y) for x,y in zip(image.pixelColor(110, y).getRgb()[:3], accent.getRgb()[:3]))
                       for y in (1,2))
        self.assertLess(distance(chosen), distance(hovered))
        self.assertLess(distance(chosen), distance(normal))

    def test_target_split_keeps_other_plots_and_undo(self):
        from app.ui.card_layout import leaves
        from PySide6.QtWidgets import QApplication
        w = self.w
        ws = w._active_ws()
        first, target = ws["panels"][0], ws["panels"][-1]
        before = w._workspace_state(ws)
        parent = first.parentWidget()
        for side in ("left", "bottom", "top", "right"):
            new = w._add_component("slider", target, side)
            QApplication.processEvents()
            self.assertIs(first.parentWidget(), parent)
            self.assertTrue(new.isVisible())
            self.assertTrue(target.isVisible())
            split = new.parentWidget()
            self.assertIs(split, target.parentWidget())
            self.assertEqual(split.indexOf(new), int(side in ("right", "bottom")))
            self.assertCountEqual(leaves(ws["tree"]), [p.card_id for p in ws["panels"]])
            split.splitterMoved.emit(20, 1)
            target = new
        for _ in range(4):
            w._undo_layout()
        self.assertEqual(w._workspace_state(ws), before)

    def test_overload_draw_rotates_and_honors_sync(self):
        w = self.w
        panels = w.panels
        self.assertGreater(len(panels), 1)
        w.sync_x = False
        w._busy_until = float("inf")
        w._timed_draw = True
        w._draw_cursor = 0
        for panel in panels:
            panel.follow.setChecked(True)
        for i in range(len(panels)):
            w.buffer.append(np.ones(w.channel_count, np.float32), float(10+i))
            w._update_plots_from_buffer()
            self.assertEqual(w._drawn_plots, 1)
            self.assertAlmostEqual(panels[i].plot.viewRange()[0][1], 10+i)
        w.sync_x = True
        w.buffer.append(np.ones(w.channel_count, np.float32), 50.)
        w._update_plots_from_buffer()
        self.assertEqual(w._drawn_plots, len(panels))
        for panel in panels:
            self.assertAlmostEqual(panel.plot.viewRange()[0][1], 50.)
        w.sync_x = False
        w._timed_draw = False
        w._update_plots_from_buffer()
        self.assertEqual(w._drawn_plots, len(panels))

    def test_motion_view_renders_with_empty_and_full_trails(self):
        from app.ui.motion import SpatialView
        view = SpatialView()
        view.resize(240,140)
        for vector in (None, np.array([1., -1., .5])):
            view.vector = vector
            for size in (0,60):
                view.trail = [np.array([i*.01, .1, .2]) for i in range(size)]
                self.assertFalse(view.grab().isNull())
        view.deleteLater()

    def test_motor_pages_and_feedback(self):
        from app.plugins.motor_tools import feedback
        from app.can.dm_can_native import Frame, decode_frame
        w = self.w
        panel = w.can_panel
        self.assertEqual(set(panel.motor_pages), {":motor-dm", ":motor-dji"})
        page = panel.motor_pages[":motor-dji"]
        self.assertEqual(page.address.value(), 0x201)
        page.model.setCurrentIndex(2)
        self.assertEqual(page.address.value(), 0x205)
        w.enable_extension(":motor-dji", False)
        self.assertNotIn(":motor-dji", panel.motor_pages)
        w.enable_extension(":motor-dji", True)
        self.assertEqual(panel.motor_pages[":motor-dji"].address.value(), 0x205)
        row = dict(decode_frame(Frame()), data="10 00 FF FE FF 9C 28 00")
        self.assertEqual(feedback(row, False, 1, []), (180, -2, -100, 40, 4096))
        row["data"] = "11 FF FF FF FF FF 27 28"
        self.assertEqual(feedback(row, True, 1, [12.566,20,120]), (12.566,20,120,39,40,1))
        self.assertIsNone(feedback(row, True, 2, [12,20,120]))
        self.assertIsNone(feedback(dict(row,anomaly="bad"), True, 1, []))
        panel.add_frame(row)
        page = panel.motor_pages[":motor-dm"]
        panel.pages.setCurrentWidget(page)
        with patch.object(page, "isVisible", return_value=True):
            page.refresh()
        self.assertEqual(len(page.points),1)
        page.cards[2].click()
        self.assertEqual(page.index,2)
        import csv
        dest = self.path / "trend.csv"
        with patch("app.plugins.motor_tools.W.QFileDialog.getSaveFileName",
                   return_value=(str(dest), "CSV")):
            page.save_trend()
        with dest.open(encoding="utf-8-sig") as stream:
            header, data = list(csv.reader(stream))
        self.assertEqual(header, ["time_s", *page.names])
        self.assertEqual(list(map(float,data)), [0,12.566,20,120,39,40,1])
        panel._clear()
        self.assertFalse(page.points)

    def test_variable_csv_header_and_precision(self):
        import csv
        from app.core.recording import CsvExport
        path = self.path / "auto.csv"
        job = CsvExport(path, ("转速", "位置", "空闲"), compact=True)
        job.start()
        job.append(.00125, (1,))
        job.append(.00225, (2,3))
        job.append(.00325, (4,))
        job.finish()
        job.join(5)
        self.assertFalse(job.error)
        with path.open(encoding="utf-8-sig") as f:
            self.assertEqual(list(csv.reader(f)), [["time_s","转速","位置"],
                ["0.00125","1",""], ["0.00225","2","3"], ["0.00325","4",""]])

    def test_motor_frame_formats(self):
        from app.plugins.motor_tools import dm_packet, output_delta, REDUCTIONS
        import struct
        params = [1,2,0,0,0,.25]
        limits = [12.566,20,120]
        for mode, data in [(1,struct.pack("<ff",1,2)),(2,struct.pack("<f",2)),(3,struct.pack("<fHH",1,200,2500))]:
            self.assertEqual(dm_packet(mode,0,1,params,limits),(256*mode+1,data))
        self.assertEqual(dm_packet(0,0,1,[0]*6,limits)[1].hex(),"7fff7ff0000007ff")
        for i, end in enumerate((252,253,254,251),1):
            self.assertEqual(dm_packet(2,i,1,params,limits),(513,b"\xff"*7+bytes([end])))
        with self.assertRaises(ValueError):
            dm_packet(3,0,2047,params,limits)
        for ratio in REDUCTIONS:
            self.assertAlmostEqual(output_delta(8190,2,ratio),4*360/8192/ratio)
            self.assertAlmostEqual(output_delta(2,8190,ratio),-4*360/8192/ratio)

    def test_pointer_anchor_and_follow(self):
        from PySide6 import QtCore as C, QtGui as G
        p=self.w.panels[0]
        plot=p.plot
        vb=plot.getViewBox()
        p.follow.setChecked(False)
        p.auto_y.setChecked(False)
        plot.setRange(xRange=(0,10),yRange=(-5,5),padding=0)
        self.w.show()
        self.w.resize(1400,900)
        fixture.QtWidgets.QApplication.processEvents()
        rect=vb.sceneBoundingRect()
        point=plot.mapFromScene(rect.topLeft()+C.QPointF(rect.width()*.27,rect.height()*.7))
        def wheel(at, delta):
            plot.wheelEvent(G.QWheelEvent(C.QPointF(at),C.QPointF(at),C.QPoint(),C.QPoint(0,delta),
                C.Qt.MouseButton.NoButton,C.Qt.KeyboardModifier.NoModifier,C.Qt.ScrollPhase.ScrollUpdate,False))
        def anchor():
            v=vb.mapSceneToView(plot.mapToScene(point))
            return v.x(),v.y()
        before=anchor()
        wheel(point,120)
        np.testing.assert_allclose(anchor(),before,atol=1e-6)
        np.testing.assert_allclose(np.diff(plot.viewRange()),10/1.14)
        wheel(point,-120)
        np.testing.assert_allclose(plot.viewRange(),[[0,10],[-5,5]],atol=1e-6)
        wheel(plot.mapFromScene(rect.bottomLeft()+C.QPointF(20,5)),60)
        np.testing.assert_allclose(plot.viewRange()[1],[-5,5])
        saved=plot.viewRange()[0]
        wheel(plot.mapFromScene(vb.sceneBoundingRect().topLeft()+C.QPointF(-5,20)),120)
        np.testing.assert_allclose(plot.viewRange()[0],saved)
        p._live_edge=10
        p.set_time_view(6,8)
        p._snap_latest()
        self.assertFalse(p.follow.isChecked())
        p.set_time_view(9,11)
        p._snap_latest()
        self.assertTrue(p.follow.isChecked())
        np.testing.assert_allclose(plot.viewRange()[0],[8,10])
        self.assertAlmostEqual(p.follow_width,2)

        from PySide6.QtTest import QTest
        p.set_time_view(7.5,9.5)
        pos=plot.mapFromScene(vb.sceneBoundingRect().center())
        target=pos-C.QPoint(int(vb.width()*.35),0)
        QTest.mousePress(plot.viewport(),C.Qt.MouseButton.LeftButton,pos=pos)
        QTest.mouseMove(plot.viewport(),target,delay=25)
        QTest.mouseRelease(plot.viewport(),C.Qt.MouseButton.LeftButton,pos=target)
        self.assertTrue(p.follow.isChecked())
        np.testing.assert_allclose(plot.viewRange()[0],[8,10])
