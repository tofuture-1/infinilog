import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np
from PySide6 import QtCore, QtWidgets as W, QtTest

from infinilog import MainWindow, SKINS
from app.can.dm_can_native import Frame, decode_frame
from app.core.project_archive import pack, unpack
from app.core.scope_sources import normalized, MotorBuffer, statistics
from app.ui import projects, scope_tools
from app.ui.localization import set_language


class ScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.default = self.root / "infinilog_config.json"
        self.default.write_text(json.dumps(dict(language="zh",theme="iris",channel_count=2,
                                               channel_names=["Tracker","Measured"],save_history=True)))
        self.w = None

    def tearDown(self):
        if self.w:
            self.w.close()
            self.w.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()
        self.app.project_language = None
        set_language("zh")

    def launch(self, path=None):
        self.w = w = MainWindow(str(path or self.default))
        w.resize(1280,780)
        w.show()
        self.app.processEvents()
        return w

    def test_can_append_preserves_selection_and_reorder_invalidates_it(self):
        from app.can.can_panel import FrameModel
        model = FrameModel(None)
        a, b, c = (dict(seq=i) for i in range(3))
        model.show_frames((a,))
        selected = QtCore.QPersistentModelIndex(model.index(0, 0))
        model.show_frames((a, b))
        self.assertTrue(selected.isValid())
        self.assertEqual(selected.data(), 0)
        model.show_frames((b, a, c))
        self.assertFalse(selected.isValid())
        model.show_frames((a, c))
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.index(1, 0).data(), 2)

    def test_workbench_switch_keeps_data_and_finishes_painting(self):
        w = self.launch()
        page = w.can_panel
        with patch.object(page, "discover"):
            for _ in range(3):
                w.workbench_tabs.setCurrentIndex(1)
                w.workbench_tabs.setCurrentIndex(0)
            self.app.processEvents()
            self.assertTrue(w.top_split.updatesEnabled())
            self.assertTrue(w.panels[0].plot.isVisible())
            w.workbench_tabs.setCurrentIndex(1)
            self.app.processEvents()
            page.pages.setCurrentIndex(1)
            page.add_frame(dict(decode_frame(Frame()), id=1, data="01 02", dlc=2))
            page._refresh()
            self.assertEqual(page.snapshot[0]["total"], 1)
            self.assertTrue(page.dirty)
            page.pages.setCurrentIndex(0)
            page._refresh()
            self.assertEqual(page.model.rowCount(), 1)
            self.assertFalse(page.dirty)
            w.workbench_tabs.setCurrentIndex(0)
            self.app.processEvents()
            self.assertTrue(w.top_split.updatesEnabled())
            self.assertTrue(w.right_sidebar.isVisible())

    def test_minimized_window_skips_plot_until_restored(self):
        with patch.object(MainWindow, "_refresh_ports"):
            w = self.launch()
        w.timer.stop()
        w.showMinimized()
        self.app.processEvents()
        with patch.object(w, "_update_plots_from_buffer") as draw:
            w._next_draw = 0
            w._tick_impl()
            draw.assert_not_called()
            w.showNormal()
            self.app.processEvents()
            draw.reset_mock()
            w._next_draw = 0
            w._tick_impl()
            draw.assert_called_once()

    def test_scrolling_axis_and_bar_visibility(self):
        w = self.launch()
        panel = w.panels[0]
        top = panel.plot.getAxis("top")
        self.assertFalse(top.isVisible())
        panel._toggle_channel(0, True, False)
        self.assertTrue(top.isVisible())
        panel._toggle_channel(0, False, False)
        self.assertFalse(top.isVisible())
        bottom = panel.plot.getAxis("bottom")
        for lo,hi in ((0.,10.),(-.001,.002),(1e6,1e6+.01)):
            panel.plot.setXRange(lo,hi,padding=0)
            self.assertFalse(panel.plot.grab().isNull())
        self.assertEqual(bottom.tickStrings([.001,.002],1,.001), ["0.001","0.002"])
        bottom.setTicks([[(1., "A"), (2., "B")]])
        panel.plot.setXRange(0,3,padding=0)
        self.assertFalse(panel.plot.grab().isNull())
        self.assertIsNotNone(bottom.picture)

    def test_language_and_inline_name(self):
        result = []
        def switched():
            dialog = self.app.activeModalWidget()
            result.append(dialog.windowTitle())
            tree = dialog.findChild(W.QListWidget)
            QtTest.QTest.keyClick(tree, QtCore.Qt.Key.Key_F2)
            editor = tree.findChild(W.QLineEdit)
            if editor:
                editor.setText("Bench 1")
                QtTest.QTest.keyClick(editor, QtCore.Qt.Key.Key_Return)
                QtTest.QTest.qWait(30)
            result.append(tree.item(0).text())
            for btn in dialog.findChildren(W.QPushButton):
                if btn.text()=="Open":
                    btn.click()
                    return
            dialog.reject()
        def switch():
            dialog = self.app.activeModalWidget()
            result.append(dialog.windowTitle())
            QtCore.QTimer.singleShot(100,switched)
            dialog.findChild(W.QComboBox).activated.emit(1)
        QtCore.QTimer.singleShot(50,switch)
        selected = projects.choose(self.default,skins=SKINS)
        self.assertEqual(result,["INFINILOG · 选择工程","INFINILOG · Projects","Bench 1"])
        with patch("infinilog.CONFIG_PATH",str(self.default)), patch("infinilog.HISTORY_PATH",str(self.root/"test.npz")):
            w = self.launch(selected)
        self.assertEqual(w.language,"en")
        self.assertIn("Bench 1",w.project_caption.text())
        self.assertTrue(w._save_now())
        self.assertEqual(json.loads(self.default.read_text("utf8"))["language"],"en")

    def test_archive_history_and_validation(self):
        root = self.root/"projects"
        root.mkdir()
        h = self.root/"infinilog_history.npz"
        np.savez(h,ts=[1.,2.],data=[[2.,4.],[4.,9.]])
        dest = self.root/"export.zip"
        pack(self.default,dest,h)
        path = unpack(dest,root,"Imported")
        w = self.launch(path)
        self.assertEqual(w.theme,"iris")
        self.assertEqual(w.channel_names[:2],["Tracker","Measured"])
        self.assertEqual(w.buffer.latest_ts(),2.)
        with self.assertRaises(ValueError):
            unpack(dest,root,"Imported")
        with zipfile.ZipFile(dest,"w") as z:
            z.writestr("../bad.json","{}")
        with self.assertRaises(ValueError):
            unpack(dest,root,"Unsafe")
        self.assertFalse((root/"Unsafe").exists())

    def test_recover_config(self):
        w = self.launch()
        self.assertTrue(w._save_now())
        w.close()
        self.default.write_text("{")
        w = self.launch()
        self.assertFalse(w._config_error)
        self.assertEqual(w.theme,"iris")
        self.assertTrue(w._save_now())
        self.assertEqual(next(self.root.glob("*.damaged-*")).read_text(),"{")

    def test_scalar_math(self):
        data = statistics(np.arange(4),np.array([0.,np.nan,3.,4.]))
        self.assertEqual(data["count"],3)
        self.assertEqual(data["delta"],4.)
        self.assertAlmostEqual(data["rms"],(25/3)**.5)
        for spec in [None,{},dict(kind="dji",motor=10),dict(kind="dm",motor=0,rx=0,limits=[0,1,2],field=0),
                     dict(kind="math",a=40),dict(kind="math",a=0,scale=float("nan"))]:
            with self.assertRaises(ValueError):
                normalized(spec)

    def test_dji_wrap_direction_and_gaps(self):
        for model,ratio in enumerate([3591/187,36,1]):
            spec=normalized(dict(kind="dji",motor=1,model=model,field=6,direction=-1))
            m = MotorBuffer(spec)
            for t,encoder in [(1,8191),(1.01,1),(1.02,3)]:
                row = dict(decode_frame(Frame()),ts=t,id=spec["rx"],
                           data=encoder.to_bytes(2,"big").hex()+"003c00012900")
                m.add(row)
            self.assertAlmostEqual(m.last[1][6],-4*360/8192/ratio)
            self.assertAlmostEqual(m.last[1][5],-60/ratio)
            self.assertEqual(np.isnan(m.last[1][3]),model==1)
            m.add(dict(row,ts=0))
            self.assertEqual(m.skipped,1)
            m.add(dict(row,ts=3))
            self.assertEqual(m.gaps,1)
            self.assertEqual(m.last[1][6],0.)

    def test_multi_plot_and_export(self):
        w = self.launch()
        p = w.panels[0]
        dm = dict(kind="dm",motor=1,rx=0,limits=[12.5,30,10],field=0)
        srcs = [dm,dict(kind="dji",motor=2,field=1),dict(kind="math",a=0,b=1,scale=2,offset=1,unit="rad")]
        w._apply_ai_control("set_plot", dict(index=0,sources=srcs,channels=[0]))
        w.scope.update()
        base = w.scope.origin
        for i in range(4):
            w.buffer.append(np.array([i+1.,i/2]),i*.25)
            for rx,data in [(0,"11 ff ff ff ff ff 22 33"),(0x202,"10 00 00 3c 00 01 12 00")]:
                w.can_panel.add_frame(dict(decode_frame(Frame()),id=rx,ts=base+i*.25,data=data,dlc=8))
        w.scope.update()
        w._update_plots_from_buffer()
        self.assertEqual(len(p.extra),3)
        self.assertTrue(p.channel_btn.text().endswith(" 4"))
        self.assertTrue(p.count_label.text().endswith("+3"))
        for curve,expected in zip(p.extra,([12.5]*4,[60]*4,[3,4,5,6])):
            np.testing.assert_allclose(curve.getData()[1],expected)
        args = dict(index=0,range_s=[0,.75])
        summary = w._apply_ai_control("measure_plot",args)
        self.assertEqual(len(summary["channels"]),4)
        self.assertEqual(summary["channels"][-1]["mean"],4.5)
        w._apply_ai_control("export_plot",args)
        w.scope_writer.join(5)
        dest = next((self.root/"AI-recordings").glob("*.csv"))
        with dest.open(encoding="utf-8-sig") as f:
            rows=list(csv.reader(f))
        self.assertEqual(len(rows),17)
        self.assertEqual(sum(bool(r[-1]) for r in rows[1:]),8)
        w.enable_extension(":motor-dji",False)
        w.scope.update()
        w._update_plots_from_buffer()
        self.assertEqual(len(w.scope.motors),1)
        self.assertIsNone(p.extra[1].getData()[1])
        self.assertTrue(w._save_now())
        w.close()
        w=self.launch()
        self.assertEqual(len(w.panels[0].sources),3)
        self.assertFalse(w.extension_active(":motor-dji"))

    def test_motor_only_clear_and_measure(self):
        w = self.launch()
        p = w.panels[0]
        page = w.can_panel.motor_pages[":motor-dm"]
        page.model.setCurrentIndex(3)
        self.assertEqual([x.value() for x in page.limits],[12.5,20.,150.])
        scope_tools.configure(p,[scope_tools.page_spec(page,2)])
        w.scope.update()
        for t in (0.,.5,1.):
            w.can_panel.add_frame(dict(decode_frame(Frame()),id=0,ts=w.scope.origin+t,
                                       data="11 ff ff ff ff ff 22 33",dlc=8))
        w.scope.update()
        w._update_plots_from_buffer()
        self.assertAlmostEqual(p._live_edge,1.)
        self.assertEqual(p.extra[0].getData()[1][-1],150.)
        scope_tools.measure(w,p)
        w.can_panel._clear()
        w.scope.update()
        w._update_plots_from_buffer()
        self.assertIsNone(p.extra[0].getData()[1])
        for d in w.findChildren(W.QDialog):
            d.close()

    def test_decoder_provider_lifecycle(self):
        w = self.launch()
        p = w.panels[0]
        w.enable_extension("dm-feedback",True)
        field = w.can_panel.decoder[0]
        w._apply_ai_control("set_plot",dict(index=0,sources=[dict(kind="signal",signal=field)]))
        w.scope.update()
        w.can_panel.add_frame(dict(decode_frame(Frame()),id=field["id"],ts=w.scope.origin,
                                   data="11 00 00 00 00 00 00 00",dlc=8))
        w.scope.update()
        w.source_tree.refresh()
        w.source_tree.expandAll()
        w.source_tree.refresh()
        w._update_plots_from_buffer()
        self.assertEqual(p.extra[0].getData()[1][0],1)
        self.assertEqual(w.scope.quality()["errors"],0)
        w.enable_extension("dm-feedback",False)
        w.scope.update()
        w._update_plots_from_buffer()
        self.assertFalse(w.scope.motors)
        self.assertIsNone(p.extra[0].getData()[1])

    def test_clock_drift_and_csv_preserve_host_time(self):
        from app.core.scope_clock import ScopeClock
        base = 50123.45
        clock = ScopeClock(base)
        self.assertEqual(clock.to_plot(base+2), 2.)
        for t in range(1201):
            clock = clock.observe(float(t), t*1.007)
        self.assertAlmostEqual(clock.correction_ms, 8400, delta=10)
        # At 20 minutes a 1s selection would otherwise contain no CAN samples.
        samples = base+np.array([0., 0.125, 731.13, 1199.9, 1200., 1202.])
        x = clock.to_plot(samples)
        self.assertAlmostEqual(x[-2], 1208.4, delta=.01)
        np.testing.assert_allclose(clock.to_host(x), samples, rtol=0, atol=1e-9)
        self.assertTrue(np.all(np.diff(x)>0))
        self.assertIs(clock,clock.observe(1202.,2000.))
        self.assertIs(clock,clock.observe(1202.,float("nan")))
        next_clock = clock.observe(1202.,1210.414)
        self.assertIsNot(next_clock,clock)
        dest=self.root/"drift.csv"
        scope_tools.write_csv(dest,[("DM",x,np.arange(len(x)), "dm")],clock)
        with dest.open(encoding="utf-8-sig") as f:
            values = [float(r["can_monotonic_s"]) for r in csv.DictReader(f)]
        np.testing.assert_allclose(values,samples,rtol=0,atol=1e-9)

    def test_fixed_rate_and_host_clock(self):
        from app.core.acquisition import SerialWorker, ChannelBuffer
        for rate in (0, 50):
            worker = SerialWorker(ChannelBuffer(1,100),"virtual",115200,"FireWater",sample_rate=rate)
            worker._append_batch([np.array([0.])],1.)
            worker._append_batch([np.array([1.])],1.019)
            if rate:
                self.assertEqual(worker.clock_pair,(1.019,1.02))
            else:
                self.assertIsNone(worker.clock_pair)
                self.assertEqual(worker.buffer.latest_ts(),1.019)

    def test_board_clock_overlay_and_reconnect(self):
        from app.core.acquisition import SerialWorker
        from unittest.mock import patch
        w=self.launch()
        panel=w.panels[0]
        spec=dict(kind="dm", motor=1, rx=0, field=0, limits=[12.566,20,120])
        scope_tools.configure(panel,[spec])
        worker=SerialWorker(w.buffer,"virtual",115200,"FireWater",clock_channel=1)
        worker._t0=100.
        with patch.object(w,"worker",worker), patch("app.core.scope_sources.time",monotonic=lambda:100.,perf_counter=lambda:100.):
            for i in range(501):
                worker._append_batch([np.array([i*1007.,1.])],float(i))
                w.scope.update()
            w.can_panel.add_frame(dict(decode_frame(Frame()),id=0,ts=600.,dlc=8,data="01 90 52 7F F8 00 12 0E"))
            w.scope.update()
            t,y=w.scope.read(panel.sources[0],503.,504.)
            self.assertAlmostEqual(t[0],503.5,delta=.015)
            self.assertAlmostEqual(y[0],1.602412,places=5)
            self.assertEqual(w.buffer.latest_ts(),worker.clock_pair[1])
            self.assertAlmostEqual(w.scope.bounds(panel)[0][1],t[0])
            self.assertGreater(w.scope.quality()['clock_correction_ms'],3480)
            worker._t0=610.
            worker.clock_pair=None
            w.scope.update()
            self.assertEqual(w.scope.quality()['clock_correction_ms'],0.)

    def test_dji_speed_example(self):
        from app.can.can_signals import load_decoder, decode
        fields = load_decoder(Path(__file__).resolve().parents[1]/"examples"/"dji_speed.json")
        row = dict(id=0x201, extended=False, remote=False, data="01 02 ff 9c 00 00 00 00")
        self.assertEqual(decode(row, fields)[0]["value"], -100)
        self.assertFalse(decode(dict(row,id=0x202),fields))

    def test_invalid_plot_does_not_change_sources(self):
        w=self.launch()
        with self.assertRaises(ValueError):
            w._apply_ai_control("set_plot",dict(index=0,sources=[dict(kind="math",a=1)],range_s=[1,0]))
        self.assertEqual(w.panels[0].sources,[])
        with self.assertRaises(ValueError):
            w._apply_ai_control("set_plot",dict(index=0,sources=[dict(kind="signal",signal={"id":99})]))
        self.assertEqual(w.panels[0].sources,[])

    def test_failed_archive_import_retains_existing(self):
        root = self.root/"projects"
        saved = projects.create(root,"old",self.default)
        before=saved.read_bytes()
        source=self.root/"test.zip"
        with zipfile.ZipFile(source,"w") as z:
            z.writestr("project.json","{}")
            z.writestr(".extensions/../../rogue.json","{}")
        with self.assertRaises(ValueError):
            unpack(source,root,"new")
        self.assertEqual(before,saved.read_bytes())
        self.assertFalse((root/"new").exists())
