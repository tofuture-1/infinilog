import numpy as np
from PySide6 import QtCore as C, QtTest, QtWidgets as W
from tests import test_v154
import unittest


class LayoutHistoryTests(unittest.TestCase):
    setUpClass = classmethod(test_v154.ChannelSettingsTests.setUpClass.__func__)
    setUp = test_v154.ChannelSettingsTests.setUp

    def test_navigation_history(self):
        w = self.w
        self.assertFalse(w.undo_btn.isEnabled())
        w._add_component("value")
        self.assertTrue(w.undo_btn.isEnabled())
        w.undo_btn.click()
        self.assertEqual(len(w._active_ws()["panels"]), 1)
        self.assertTrue(w.redo_btn.isEnabled())
        w.redo_btn.click()
        self.assertEqual(len(w._active_ws()["panels"]), 2)
        w.lock_btn.click()
        self.assertFalse(w.undo_btn.isEnabled())
        w.lock_btn.click()
        w._add_workspace()
        self.assertFalse(w.undo_btn.isEnabled())
        w.header_tabs.setCurrentIndex(0)
        w._undo_layout()
        w._add_component("plot")
        self.assertFalse(w.redo_btn.isEnabled())

    def test_shortcuts_and_edit(self):
        w = self.w
        w.activateWindow()
        w._add_component("value")
        QtTest.QTest.qWait(100)
        edit = w.send_edit
        edit.setFocus()
        QtTest.QTest.keyClicks(edit, "abc")
        QtTest.QTest.keyClick(edit, C.Qt.Key.Key_Z, C.Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(w._active_ws()["panels"]), 2)
        self.assertEqual(edit.toPlainText(), "")
        w.header_tabs.setFocus()
        for key, count in [(C.Qt.Key.Key_Z, 1), (C.Qt.Key.Key_Y, 2)]:
            QtTest.QTest.keyClick(w.header_tabs, key, C.Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(len(w._active_ws()["panels"]), count)

    def test_stable_action_row(self):
        w = self.w
        w.resize(1510, 800)
        w._add_workspace()
        QtTest.QTest.qWait(230)
        p = w.panels[0]
        y = p.auto_y.mapTo(p,C.QPoint()).y()
        for button in (p.new_btn,p.max_btn,p.close_btn):
            QtTest.QTest.mouseMove(button)
            for _ in range(9):
                QtTest.QTest.qWait(17)
                self.assertEqual(p.auto_y.mapTo(p,C.QPoint()).y(), y)
                self.assertEqual(button.iconSize(), C.QSize(16,16))
        self.assertLess(w.project_btn.x(),w.update_btn.x())
        self.assertLess(w.update_btn.x(),w.undo_btn.x())
        self.assertLess(w.undo_btn.x(),w.redo_btn.x())
        self.assertLess(w.redo_btn.x(),w.workbench_tabs.x())
        self.assertEqual(w.header_tabs.height(),w.ws_add_btn.height())

    def test_splitter_drag_is_one_edit(self):
        w = self.w
        w._add_component("value")
        QtTest.QTest.qWait(130)
        ws = w._active_ws()
        split = next(s for s in ws["host"].findChildren(W.QSplitter) if s.isVisible() and s.count() == 2)
        handle = split.handle(1)
        old = len(ws["undo"])
        QtTest.QTest.mousePress(handle, C.Qt.LeftButton)
        for x in (10,20,30):
            split.moveSplitter(split.sizes()[0]+x, 1)
        QtTest.QTest.mouseRelease(handle,C.Qt.LeftButton)
        self.assertEqual(len(ws["undo"]),old+1)
        w._undo_layout()
        self.assertEqual(len(ws["panels"]),2)

    def test_marker_and_layout_order(self):
        w = self.w
        w._add_marker_at(1.5, prompt=False, label="A")
        w._add_component("value")
        w._on_marker_label(0, "B")
        w._on_marker_visible(0, False)
        w._delete_marker(0)
        for expected in [("B", False), ("B", True), ("A", True)]:
            w.undo_btn.click()
            self.assertEqual((w.markers[0]["label"],w.markers[0]["visible"]), expected)
        w.undo_btn.click()
        self.assertEqual(len(w._active_ws()["panels"]),1)
        w.undo_btn.click()
        self.assertFalse(w.markers)
        for _ in range(5):
            w.redo_btn.click()
        self.assertFalse(w.markers)
        self.assertEqual(len(w._active_ws()["panels"]),2)
        w._add_workspace()
        w._lock_workspace(True)
        w.undo_btn.click()
        self.assertEqual(w.markers[0]["label"],"B")
        w._add_marker_at(2, prompt=False)
        self.assertFalse(w.redo_btn.isEnabled())

    def test_column_only_readout(self):
        w,p=self.w,self.p
        p.follow.setChecked(False)
        p.crosshair.setChecked(True)
        for i in range(1,5):
            w.buffer.append(np.array([i, i*10],np.float32),float(i))
        p.plot.setXRange(.5,3.5,padding=0)
        p.plot.setYRange(0,45,padding=0)
        p.readout.setChecked(True)
        w._update_plots_from_buffer()
        self.app.processEvents()
        vb=p.plot.getViewBox()
        for enabled, mode, expected in [(True,"all",1),(True,"point",3),(False,"point",3),(True,"all",1)]:
            p.set_snap(enabled,12,True,mode)
            p._on_mouse_moved(vb.mapViewToScene(C.QPointF(1,1)))
            self.assertEqual([int(p.readout_items[i].toPlainText().split()[-1]) for i in (0,1)], [expected,expected*10])
            self.assertEqual(w.rows[0].value.text(),"4.0000")
        p._hide_crosshair()
        self.assertEqual(p.readout_items[0].toPlainText().split()[-1],"3")
        w.plot_paused=True
        w.buffer.append(np.array([5,50],np.float32),5.)
        w._update_plots_from_buffer()
        self.assertEqual(w.rows[0].value.text(),"5.0000")
        self.assertEqual(p.readout_items[0].toPlainText().split()[-1],"3")
