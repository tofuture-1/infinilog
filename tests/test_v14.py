import hashlib
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

import numpy as np
import app.updates.app_update as updates
import app.ui.card_layout as tree
from app.core.acquisition import SerialWorker
from app.ui.components import payload
from app.core.config_migration import migrate
from app.ui.csv_replay import ReplayDialog
from app.ui.motion import quaternion, rotation, fuse
from tests import test_infinilog as fixture
from tests import test_app_update


class ModelTests(unittest.TestCase):
    def test_merge_split_and_invalid_layout(self):
        root = tree.insert(tree.grid(["a","b"]), "b", "c", "left")
        self.assertEqual(tree.leaves(root), ["a","c","b"])
        tree.validate_layout(root, ["a","b","c"])
        for ids in [["a","b"],["a","b","b"]]:
            with self.assertRaises(ValueError):
                tree.validate_layout(root, ids)
        root["sizes"][0] = 0
        with self.assertRaises(ValueError):
            tree.validate_layout(root, ["a","b","c"])

    def test_settings(self):
        for version in (1,2):
            raw = dict(version=version, theme="jade", baud=230400, channel_names=["a"],
                       workspaces=[dict(name="A",panels=[dict(channels=[0])])])
            new = migrate(raw)
            self.assertEqual(new["version"],3)
            for key in ("theme","baud","channel_names"):
                self.assertEqual(raw[key],new[key])
            self.assertEqual(migrate(new),new)
            self.assertEqual(raw["version"],version)
        with self.assertRaises(ValueError):
            migrate(dict(workspaces=[dict(panels=[dict(type="slider", options=dict(step=0))])]))

    def test_motion(self):
        for sign in (1,-1):
            np.testing.assert_allclose(quaternion([sign,0,0,sign]), rotation(0,0,np.pi/2),atol=1e-10)
        for value in (0,np.nan,np.inf):
            with self.assertRaises(ValueError):
                quaternion([value,0,0,0])
        data = np.zeros((6,1001))
        data[2] = 1
        data[5] = 90
        state = fuse(np.arange(1001)*.001,data,(None,np.eye(3)),True,1)
        np.testing.assert_allclose(state[1],rotation(0,0,np.pi/2),atol=1e-10)
        np.testing.assert_allclose(fuse([2],data,state,True,1)[1],np.eye(3))

    def test_gitee_is_independent(self):
        def mirror(url):
            self.assertTrue(url.startswith(updates.GITEE + "/"))
            f = BytesIO(b"e"*64)
            f.geturl = lambda: url.replace("/latest","/tag/v1.4.1")
            return f
        with patch.object(updates,"latest_release",side_effect=AssertionError), patch.object(updates,"_request",mirror):
            result = updates.find_update("gitee","1.4.0")
            self.assertEqual((result.version, result.source, result.digest), ("v1.4.1", "Gitee", "e"*64))
            self.assertIsNone(updates.find_update("gitee","1.4.1"))
        with self.assertRaises(ValueError):
            updates.check_host("https://gitee.com.invalid/file","gitee")

    def test_github_is_independent(self):
        with patch.object(updates,"latest_gitee",side_effect=AssertionError), patch.object(updates,"latest_release",return_value=None):
            self.assertIsNone(updates.find_update("github","1.4.0"))

    def test_auto_source_order_and_failure(self):
        gh = updates.Release("v1.4.1","https://github.com/x","a"*64)
        ge = updates.Release("v1.4.2","https://gitee.com/x","b"*64,source="Gitee")
        with patch.object(updates,"latest_release",return_value=gh) as github, patch.object(updates,"latest_gitee",return_value=ge) as gitee:
            self.assertEqual(updates.find_update("auto","1.4.0"), ge)
            github.return_value = None
            self.assertEqual(updates.find_update("auto","1.4.0"), ge)
            github.side_effect = OSError("offline")
            self.assertEqual(updates.find_update("auto","1.4.0"), ge)
            gitee.return_value = None
            with self.assertRaisesRegex(ValueError, "GitHub"):
                updates.find_update("auto","1.4.0")
            gitee.side_effect = ValueError("bad digest")
            with self.assertRaisesRegex(ValueError, "Gitee"):
                updates.find_update("auto","1.4.0")
            github.side_effect = None
            github.return_value = gh
            self.assertEqual(updates.find_update("auto","1.4.0"), gh)
            gitee.side_effect = None
            github.return_value = None
            self.assertIsNone(updates.find_update("auto","1.4.0"))

    def test_auto_source_conflict(self):
        gh = updates.Release("v1.4.1","https://github.com/x","a"*64)
        ge = updates.Release("1.4.1","https://gitee.com/x","b"*64,source="Gitee")
        with patch.object(updates,"latest_release",return_value=gh), patch.object(updates,"latest_gitee",return_value=ge) as gitee:
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                updates.find_update("auto","1.4.0")
            gitee.return_value = updates.Release(ge.version,ge.archive,gh.digest,source="Gitee")
            result = updates.find_update("auto","1.4.0")
            self.assertEqual({result.archive,*result.alternatives},{gh.archive,ge.archive})

    def test_restart_download(self):
        case = test_app_update.AppUpdateTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.archive("1.4.0")
        body = (case.root/updates.PACKAGE).read_bytes()
        release = updates.Release("1.4.0","first",hashlib.sha256(body).hexdigest(),alternatives=("second",))
        steps = []
        with patch.object(updates,"_request",side_effect=[BytesIO(b"bad"),BytesIO(body)]):
            stage,v = updates.stage_update(case.installed,release=release,current="1.3.8",progress=steps.append)
        self.assertEqual((stage/"package.zip").read_bytes(),body)
        self.assertIn(0,steps)


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.WindowTests.setUpClass()

    def setUp(self):
        context = fixture.WindowTests()
        self.addCleanup(context.doCleanups)
        context.setUp()
        self.w = context.window
        self.root = Path(context.tmp.name)

    def test_lock_undo_and_import(self):
        w = self.w
        ws = w._active_ws()
        old = len(ws["panels"])
        c = w._add_component("value")
        w._toggle_maximize(c)
        w._toggle_maximize(c)
        tpl = w._template_payload("workspaces")
        w._lock_workspace(True)
        w._remove_panel(c)
        self.assertIsNone(w._add_component("imu"))
        self.assertEqual(len(ws["panels"]),old+1)
        with self.assertRaises(ValueError):
            w._apply_template("workspaces",tpl)
        w._lock_workspace(False)
        w._undo_layout()
        self.assertEqual(len(ws["panels"]),old)
        w._apply_template("workspaces",tpl)
        self.assertEqual(w._active_ws()["panels"][-1].kind,"value")
        self.assertTrue(w._save_now())

    def test_unknown_card(self):
        card = dict(type="future",id="test",metadata={"example":24})
        self.w._apply_template("workspaces",dict(type="workspaces",version=2,
            workspaces=[dict(name="X",panels=[card],layout="test")]))
        self.assertEqual(self.w._workspace_state(self.w._active_ws())["panels"][0],card)

    def test_controls(self):
        w = self.w
        worker = SerialWorker(w.buffer,"mock",115200,"JustFloat")
        worker.running = True
        written = []
        worker.ser = Mock(is_open=True,write=lambda b: written.append(b) or len(b))
        w.worker = worker
        self.addCleanup(setattr,w,"worker",None)
        button = w._add_component("button")
        slider = w._add_component("slider")
        button.options.update(mode="hold",text="on",release="off")
        slider.options.update(text="p{value}",precision=1)
        for c in (button,slider):
            c.refresh(None,None,w.buffer,worker)
            c.arm.setChecked(True)
        button._press()
        worker._write_pending()
        slider.control.setValue(13)
        slider._commit_slider()
        worker._write_pending()
        slider._commit_slider()
        w._disarm_cards()
        button.release()
        for _ in range(3):
            worker._write_pending()
        self.assertEqual(written,[b"on",b"p13.0",b"off"])
        self.assertFalse(slider.arm.isChecked())
        self.assertEqual(payload(dict(text="AA FF",hex=True),1),b"\xaa\xff")

    def test_replay_sensor_and_gravity(self):
        c = self.w._add_component("accel")
        c.bindings.extend(range(7))
        c.options["remove"] = True
        path = self.root/"s.csv"
        path.write_text("time_s,x,y,z,w,i,j,k\n0,0,0,1,1,0,0,0\n1,1,0,1,1,0,0,0\n")
        d = ReplayDialog(self.w,path,self.w._channel_colors())
        self.addCleanup(d.close)
        d.loader.join(3)
        d._poll()
        d.picker.setCurrentIndex(1)
        self.assertTrue(d.preview.header.isHidden())
        self.assertGreaterEqual(d.views.indexOf(d.preview), 0)
        np.testing.assert_allclose(d.preview.view.vector,[0,0,0])
        d.seek(1)
        np.testing.assert_allclose(d.preview.view.vector,[.5,0,0])
        np.testing.assert_array_equal(c.view.vector,np.zeros(3))
        self.assertIsNone(c.stamp)

    def test_lock_follows_moved_tab_and_reopen(self):
        from infinilog import MainWindow
        w = self.w
        w._add_workspace()
        w._add_component("imu")
        w._lock_workspace(True)
        ws = w._active_ws()
        w.workspace_tabs.tabBar().moveTab(w.current_workspace,0)
        self.assertIs(w.workspaces[0],ws)
        self.assertIs(w._active_ws(),ws)
        self.assertTrue(w.lock_btn.isChecked())
        with self.assertRaises(ValueError):
            w._apply_ai_control("set_workspaces",{"template":w._template_payload("workspaces")})
        path = self.root/"moved.json"
        path.write_text(json.dumps(w._settings_snapshot()),encoding="utf8")
        reopened = MainWindow(str(path))
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.lock_btn.isChecked())
        self.assertEqual(reopened._active_ws()["id"],ws["id"])
        self.assertEqual(reopened._active_ws()["tree"],ws["tree"])

    def test_v2_real_history(self):
        from infinilog import MainWindow
        path = self.root/"old.json"
        history = self.root/"old_history.npz"
        t = np.arange(20)*.02
        frames = np.arange(40,dtype=np.float32).reshape(2,20)
        np.savez(history,ts=t,data=frames)
        old = dict(version=2,baud=230400,protocol="FireWater",theme="jade",channel_count=2,
                   save_history=True,channel_names=["A","B"],
                   workspaces=[dict(name="Scope",panels=[dict(channels=[0,1],line_channels=[1],bar_channels=[0])])])
        path.write_text(json.dumps(old),encoding="utf8")
        w = MainWindow(str(path))
        try:
            self.assertTrue(w._save_now())
            self.assertEqual(json.loads((self.root/"old.json.v2.bak").read_text()),old)
            self.assertEqual(w.panels[0].bar_channels,{0})
            self.assertEqual(w.panels[0].line_channels,{1})
            self.assertEqual(w.channel_names[:2],["A","B"])
            self.assertEqual(w.theme,"jade")
            np.testing.assert_allclose(w.buffer.export()[1],frames)
        finally:
            w.close()
        second = MainWindow(str(path))
        self.addCleanup(second.close)
        np.testing.assert_allclose(second.buffer.export()[0],t)
        np.testing.assert_allclose(second.buffer.export()[1],frames)

    def test_source_change_and_backpressure(self):
        w = self.w
        worker = SerialWorker(w.buffer,"mock",115200,"JustFloat")
        worker.running = True
        worker.ser = Mock(is_open=True)
        w.worker = worker
        self.addCleanup(setattr,w,"worker",None)
        c = w._add_component("slider")
        c.options.update(text="v{value}",hz=20)
        c.cfg["source"] = c.source_key()
        c.refresh(None,None,w.buffer,worker)
        c.arm.setChecked(True)
        c.control.setSliderDown(True)
        for i in range(1,80):
            c.control.setValue(i)
        self.assertEqual(worker.tx_pending.qsize(),1)
        c.control.setSliderDown(False)
        self.assertEqual(worker.tx_pending.qsize(),2)
        self.assertEqual(worker.tx_pending.queue[-1][0],b"v79.00")
        while not worker.tx_pending.full():
            worker.send(b"q")
        self.assertFalse(c.send(45))
        worker.port = "other"
        c.refresh(None,None,w.buffer,worker)
        self.assertFalse(c.arm.isEnabled())
        self.assertFalse(c.arm.isChecked())
        worker._write_pending()
        worker.ser.write.assert_not_called()

    def test_invalid_import_preserves_live_layout(self):
        ws = self.w._active_ws()
        bad = self.w._template_payload("workspaces")
        bad["workspaces"][0]["layout"] = "missing"
        with self.assertRaises(ValueError):
            self.w._apply_template("workspaces",bad)
        self.assertIs(ws,self.w._active_ws())


    def test_camera_pan_reset_and_fit(self):
        from PySide6 import QtCore, QtTest
        for kind in ("imu","accel"):
            view = self.w._add_component(kind).view
            before = view.camera[:]
            button = QtCore.Qt.MouseButton.MiddleButton
            QtTest.QTest.mousePress(view,button,pos=QtCore.QPoint(20,20))
            QtTest.QTest.mouseMove(view,QtCore.QPoint(43,31))
            QtTest.QTest.mouseRelease(view,button,pos=QtCore.QPoint(43,31))
            self.assertEqual(view.camera,before)
            self.assertEqual(view.pan,QtCore.QPointF(23,11))
            QtTest.QTest.mouseDClick(view,QtCore.Qt.MouseButton.LeftButton)
            self.assertTrue(view.pan.isNull())
            if kind=="accel":
                view.vector = np.array([-20.,2.,50.])
            for size in ((360,95),(140,270)):
                view.resize(*size)
                image = view.grab().toImage()
                self.assertFalse(image.isNull())
                if kind=="accel":
                    self.assertTrue(any(image.pixelColor(x,y).name()=="#ffd476"
                                        for x in range(5,image.width()-5) for y in range(5,image.height()-5)))

    def test_planar_and_text_frames(self):
        w = self.w
        for kind in ("imu", "accel"):
            card = w._add_component(kind)
            card.options["planar"] = True
            card.reset()
            view = card.view
            self.assertTrue(view.planar)
            view.trail = [np.array([.5, .1, 0]), np.array([.5, .8, 0])]
            self.assertFalse(view.grab().isNull())
            self.assertTrue(card.to_dict()["options"]["planar"])
        w.raw_ts.setChecked(True)
        w.raw_mode.setCurrentIndex(w.raw_mode.findData("ASCII"))
        w.raw_segments.extend([(1.125, b"D,1,"), (1.25, b"2\r"), (1.5, b"\nD,3,4\r\n")])
        w._update_raw_view()
        lines = w.raw_edit.toPlainText().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].endswith(".125] [RX] D,1,2"))
        self.assertTrue(lines[1].endswith(".500] [RX] D,3,4"))

    def test_theme_exchange(self):
        import infinilog as app
        target = self.root / "example.json"
        with patch.object(app, "SKIN_FOLDER", self.root / "skins"), patch.dict(app.SKINS):
            dialog = app.SettingsDialog(self.w)
            self.assertEqual(dialog.theme_combo.currentData(), self.w.theme)
            self.w.select_skin("jade")
            with patch.object(app.QtWidgets.QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                self.w._skin_file(False)
            with patch.object(app.QtWidgets.QFileDialog, "getOpenFileName", return_value=(str(target), "")):
                self.w._skin_file(True)
            self.assertEqual(app.SKINS["user-example"], app.SKINS["jade"])
            self.assertEqual(self.w.theme, "user-example")
            dialog.reject()

    def test_logo_serial_control(self):
        from PySide6 import QtCore, QtTest
        w = self.w
        w.show()
        fixture.WindowTests.app.processEvents()
        icon = w.quick_connect
        self.assertEqual(w._title_hit(icon.mapTo(w,icon.rect().center())), 1)
        before = w.workbench_tabs.geometry()
        renders = []
        for state in ("off","opening","waiting","receiving"):
            icon.show_state(state, True, state, "toggle")
            renders.append(icon.grab().toImage())
            self.assertIn(state, icon.accessibleName())
        self.assertTrue(all(x != y for i,x in enumerate(renders) for y in renders[i+1:]))
        self.assertEqual(before, w.workbench_tabs.geometry())
        with patch.object(w.connect_btn, "click") as click:
            QtTest.QTest.mouseClick(icon, QtCore.Qt.MouseButton.LeftButton)
            w.center_pages.setCurrentWidget(w.can_panel)
            QtTest.QTest.mouseClick(icon, QtCore.Qt.MouseButton.LeftButton)
            self.assertEqual(click.call_count, 2)
        w.resize(1500,850)
        fixture.WindowTests.app.processEvents()
        header = w.can_panel.table.horizontalHeader()
        clean = header.grab().toImage()
        w.can_panel.set_filter(2, False)
        self.assertNotEqual(clean, header.grab().toImage())

    def test_title_controls(self):
        from PySide6 import QtCore, QtTest
        from app.ui.titlebar import Symbol
        w = self.w
        w.showNormal()
        w.resize(1300, 800)
        QtTest.QTest.qWait(50)
        tabs = w.workbench_tabs
        self.assertEqual(tabs.geometry().bottom(), w.title_strip.rect().bottom())
        with patch.object(w.can_panel, "discover"):
            for index in (1, 0, 1, 0):
                tabs.setCurrentIndex(index)
                QtTest.QTest.qWait(35)
                self.assertEqual(w.center_pages.currentIndex(), index)
            QtTest.QTest.qWait(300)
            self.assertAlmostEqual(tabs.position, 0)
        controls = {b.kind: b for b in w.title_strip.findChildren(Symbol)}
        if w.integrated:
            for name in ("min", "max", "close", "pin"):
                button = controls[name]
                center = button.mapTo(w, button.rect().center())
                self.assertEqual(w._title_hit(center), 1)
                self.assertLessEqual(abs(center.y()-w.title_strip.rect().center().y()), 1)
            # The center can now contain a workspace tab or toolbar button.
            y = w.title_strip.rect().center().y()
            self.assertTrue(any(w._title_hit(QtCore.QPoint(x,y)) == 2
                                for x in range(8,w.width()-8)))
            for expected in (True, False):
                QtTest.QTest.mouseClick(controls["max"], QtCore.Qt.MouseButton.LeftButton)
                QtTest.QTest.qWait(30)
                self.assertEqual(w.isMaximized(), expected)
            import ctypes
            from ctypes.wintypes import MSG
            msg = MSG()
            msg.message, msg.wParam = 0xa3, 2
            for expected in (True, False):
                self.assertEqual(w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg)), (True, 0))
                self.assertEqual(w.isMaximized(), expected)
        panel = w.panels[0]
        for expected in (panel, None):
            panel.max_btn.click()
            self.assertIs(w.workspaces[w.current_workspace]["maximized"], expected)

    def test_update_ui(self):
        import threading
        from PySide6 import QtTest
        w = self.w
        for key in ("github","gitee","auto"):
            w._select_source(key)
            self.assertEqual(w._settings_snapshot()["update_source"],key)
        links = w.update_btn.menu().actions()[2]
        self.assertEqual(links, w.release_links.menuAction())
        self.assertEqual(len(w.release_links.actions()),2)
        self.assertEqual(w.tools_btn.menu().actions()[2], w.layout_menu.menuAction())
        for kind in ("imu","accel"):
            view = w._add_component(kind).view
            w._apply_style("daylight")
            self.assertEqual(view.background.name(),"#ffffff")
            w._apply_style("jade")
            self.assertEqual(view.accent.name(),"#64c9b5")
        gate = threading.Event()
        done = []
        w._run_update_task(lambda: gate.wait(4),done.append,"Checking")
        try:
            self.assertTrue(w.update_dialog.isVisible())
            self.assertEqual(w.update_bar.maximum(),0)
            w._download_names = ["Gitee","GitHub"]
            w._download_index = 0
            w._update_phase("read",1000)
            w._show_update_progress(620)
            self.assertEqual(w.update_bar.value(),620)
            self.assertIn("62%",w.update_btn.text())
            w._show_update_progress(0)
            self.assertIn("GitHub",w.update_detail.text())
            w._update_phase("extract",0)
            self.assertEqual(w.update_bar.maximum(),0)
        finally:
            gate.set()
            for i in range(100):
                QtTest.QTest.qWait(10)
                if done:
                    break
        self.assertEqual(done,[True])
        self.assertIsNone(w.update_dialog)
