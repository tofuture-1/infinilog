import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W, QtTest
from infinilog import MainWindow, SettingsDialog


class ChannelSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Path(tmp.name) / "project.json"
        config.write_text('{"version":3,"language":"zh","channel_count":2,"save_history":false}')
        with patch.object(MainWindow, "_refresh_ports"):
            self.w = MainWindow(str(config))
        self.addCleanup(self.w.close)
        self.w.show()
        self.w.timer.stop()
        self.app.processEvents()
        self.p = self.w.panels[0]
        self.p.select_channels([0,1])

    def test_lock_suppresses_pending_and_new_hover(self):
        button = self.p.new_btn
        QtTest.QTest.mouseMove(button)
        self.w._lock_workspace(True)
        self.assertFalse(button.isEnabled())
        QtTest.QTest.mouseMove(self.w, C.QPoint(1, 1))
        QtTest.QTest.mouseMove(button)
        QtTest.QTest.qWait(160)
        self.assertFalse(button.hint.isActive())
        self.assertEqual(button.zoom.state(), C.QAbstractAnimation.State.Stopped)
        self.assertEqual(button.iconSize(), button.zoom.startValue())
        self.w._lock_workspace(False)
        self.assertTrue(button.isEnabled())

    def test_independent_tab_backgrounds(self):
        bar = self.w.workbench_tabs
        for key in ("iris", "daylight"):
            self.w._apply_style(key)
            for index in (0, 1):
                rect = bar.tabRect(index)
                bar.status_colors = {}
                base = bar.grab(rect).toImage()
                bar.status_colors = {1-index: "#70afff"}
                self.assertEqual(base, bar.grab(rect).toImage())
        bar.status_colors = {}

    def test_terminal_drag_keeps_splitter_children(self):
        w = self.w
        w.resize(1280, 760)
        QtTest.QTest.qWait(80)
        area = w.top_split
        grip = w.terminal_header.grip
        before = area.count()
        QtTest.QTest.mousePress(grip, C.Qt.LeftButton)
        point = grip.mapFromGlobal(area.mapToGlobal(C.QPoint(area.width()-40, area.height()-100)))
        QtTest.QTest.mouseMove(grip, point)
        self.assertTrue(grip.preview.isVisible())
        self.assertEqual(area.count(), before)
        QtTest.QTest.mouseRelease(grip, C.Qt.LeftButton, pos=point)
        self.assertFalse(grip.preview.isVisible())
        self.assertEqual(w.dock_mode, 2)

    def test_display_rates(self):
        from app.ui.chart_options import DisplayTimer, rate
        self.assertEqual(rate(None), 90)
        self.assertEqual(rate(60), 60)
        clock = DisplayTimer(self.w)
        for fps in (30, 60, 90, 120):
            clock.set_rate(fps)
            elapsed = 0
            for _ in range(fps):
                elapsed += clock.interval()
                clock._advance()
            self.assertEqual(elapsed, 1000)

    def test_settings(self):
        d = SettingsDialog(self.w, section_name="channels")
        self.assertEqual(d.nav.currentItem().text(), "通道设置")
        d.search.setText("读数")
        self.assertFalse(d.nav.currentItem().isHidden())
        d.search.setText("xxxxxxx")
        self.assertTrue(all(d.nav.item(i).isHidden() for i in range(d.nav.count())))
        d.search.clear()
        d.opacity.setValue(48)
        d.separate.setCurrentIndex(1)
        d._apply()
        self.assertTrue(self.p.readout_layout.separate)
        self.assertEqual(self.p.readout_opacity,48)

    def test_cursor_and_drag(self):
        w,p = self.w,self.p
        p.crosshair.setChecked(False)
        w.snap_cb.setChecked(False)
        w.snap_mode_combo.setCurrentIndex(1)
        w.snap_mode_combo.activated.emit(1)
        self.assertTrue(w.snap_enabled and p.crosshair.isChecked())
        w.buffer.append(np.array([1,2],np.float32),1.)
        w.buffer.append(np.array([2,3],np.float32),2.)
        p.plot.setXRange(0,3,padding=0)
        p.plot.setYRange(0,4,padding=0)
        p.readout.setChecked(True)
        w._update_plots_from_buffer()
        self.app.processEvents()
        vb=p.plot.getViewBox()
        p._on_mouse_moved(vb.mapViewToScene(C.QPointF(1.1,1)))
        self.assertTrue(p.cross_v.isVisible())
        self.assertFalse(p.cross_h.isVisible())
        self.assertEqual(p.cross_v.value(),1)
        self.assertEqual(len(p.snap_dot.getData()[0]),2)
        self.assertTrue(p.readout_items[0].toPlainText().endswith("1"))
        p._hide_crosshair()
        self.assertTrue(p.readout_items[0].toPlainText().endswith("2"))
        self.assertFalse(p.legend.isVisible())
        with patch.object(w, "_add_marker_at") as mark:
            QtTest.QTest.mouseClick(p.plot.viewport(), C.Qt.MouseButton.LeftButton,
                                    C.Qt.KeyboardModifier.ControlModifier,
                                    p.plot.mapFromScene(vb.sceneBoundingRect().center()))
            mark.assert_called_once()
        p._update_readouts(2,np.array([[1,2],[2,3]]),w.channel_visible)
        viewport=p.plot.viewport()
        for separate in (False,True):
            p.readout_layout.separate=separate
            p.readout_layout.arrange()
            pos=p.plot.mapFromScene(p.readout_items[0].sceneBoundingRect().center())
            other=p.readout_items[1].pos()
            btn=C.Qt.MouseButton.MiddleButton
            mod=C.Qt.KeyboardModifier.NoModifier
            QtTest.QTest.mousePress(viewport,btn,mod,pos)
            end=pos+C.QPoint(-40,25)
            QtTest.QTest.mouseMove(viewport,end)
            QtTest.QTest.mouseRelease(viewport,btn,mod,end)
            self.assertIn("0" if separate else "group",p.readout_layout.positions)
            self.assertEqual(other==p.readout_items[1].pos(),separate)
            self.assertFalse(w.markers)

    def test_mixed_card_header_and_connection_pages(self):
        w = self.w
        w.resize(1500, 820)
        c = w._add_component("value")
        w._apply_style("iris")
        self.app.processEvents()
        self.assertEqual(c.close_btn.size(), self.p.close_btn.size())
        self.assertLessEqual(abs(c.close_btn.mapTo(c, C.QPoint()).y() -
                                 self.p.close_btn.mapTo(self.p, C.QPoint()).y()), 3)
        self.assertEqual(c.frosted, self.p.frosted)
        self.assertIs(w.fps_label.parentWidget(), w.title_strip)
        self.assertTrue(w.extension_panel.info.isHidden())

    def test_workbench_color_and_details(self):
        w = self.w
        w.resize(1440, 800)
        w.send_edit.setPlainText("draft")
        with patch.object(w.can_panel, "discover"):
            for theme in ("iris", "daylight"):
                w._apply_style(theme)
                for i in (1, 0):
                    w.workbench_tabs.setCurrentIndex(i)
                    QtTest.QTest.qWait(210)
                    w.quick_connect.show_state("waiting", True, "idle", "", "receiving", bool(i), True)
                    tabs = w.workbench_tabs
                    img = tabs.grab().toImage()
                    ratio = img.devicePixelRatio()
                    for j, expected in enumerate(("#70afff", "#31dbac") if theme == "iris" else ("#005ebd", "#006c50")):
                        rect = tabs.tabRect(j)
                        colors = {img.pixelColor(int(x*ratio), int(y*ratio)).name()
                                  for x in range(rect.left()+6, rect.right()-6)
                                  for y in range(8, tabs.height()-8)}
                        self.assertIn(expected, colors, (theme, i, j))
                    self.assertEqual(w.terminal_pages.currentIndex(), i)
                    if i:
                        self.assertTrue(w.can_panel.detail.isReadOnly())
                        self.assertFalse(w.send_edit.isVisible())
                        w.data_tabs.setCurrentIndex(0)
                        self.assertFalse(w.can_panel.stats.isHidden())
                        self.assertIs(w.can_context.currentWidget(), w.can_panel.detail)
                        w.data_tabs.setCurrentIndex(1)
                        self.assertFalse(w.can_panel.stats.isHidden())
        self.assertEqual(w.send_edit.toPlainText(), "draft")
        self.assertIs(w.project_caption.parentWidget(), w.project_btn)

    def test_example_installs_in_project(self):
        w = self.w
        panel = w.extension_panel
        path = Path(__file__).resolve().parents[1] / "examples/example-percent.ilog"
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            panel.local()
        key = "example-percent"
        self.assertIn(key, w.extensions.installed, panel.note.text())
        panel.refresh()
        panel.select(key)
        panel.details()
        content = w.plot_pages.currentWidget().findChild(W.QTextBrowser).toPlainText()
        self.assertIn("0 至 100 %", content)
        self.assertIn("examples/build_meter.py", content)
        w._close_plugin_details()
        w.enable_extension(key, True)
        kind = "meter:" + key
        self.assertIn(kind, w.components.kinds())
        self.assertIsNotNone(w._add_component(kind))
        w.enable_extension(key, False)
        self.assertNotIn(kind, w.components.kinds())

    def test_plugin_example_round_trip(self):
        from app.plugins.extension_store import Store
        import runpy
        build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples/build_meter.py"))["build"]
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            for version in ("1.0.0", "1.0.1"):
                package = build(version)
                store.install(package["manifest"], package["data"].encode())
            store = Store(directory)
            self.assertEqual(store.installed["example-percent"]["version"], "1.0.1")
            store.rollback("example-percent")
            self.assertEqual(store.installed["example-percent"]["version"], "1.0.0")
            with self.assertRaises(ValueError):
                store.install(build("1.0.2")["manifest"], b"{}")

    def test_workbench_shell_alignment_and_connection_surface(self):
        w = self.w
        w.resize(1500, 820)
        w._apply_style("iris")
        bar = w.workbench_tabs
        with patch.object(w.can_panel, "discover"):
            places = []
            for i in (0, 1, 0):
                bar.setCurrentIndex(i)
                QtTest.QTest.qWait(220)
                pages = w.workspace_strip.can_tabs if i else w.header_tabs
                places.append((w.left_toggle.mapTo(w, C.QPoint()).x(),
                               w.channel_panel_btn.mapTo(w, C.QPoint()).x(),
                               pages.tabRect(0).size()))
                rect = bar.tabRect(i)
                for states, expected in (({}, "#b29bf5"), ({1-i: "#70afff"}, "#b29bf5"),
                                         ({i: "#70afff"}, "#191725")):
                    bar.status_colors = states
                    image = bar.grab(rect).toImage()
                    px = round(9 * image.devicePixelRatio())
                    self.assertEqual(image.pixelColor(px, image.height() // 2).name(), expected)
            self.assertEqual(places[0], places[1])
            self.assertEqual(places[1], places[2])
            self.assertLess(w.project_btn.x(), w.update_btn.x())
            self.assertLess(bar.x(), w.fps_label.x())
            self.assertLess(w.update_btn.x(), bar.x())
            self.assertLessEqual(abs(w.redo_btn.geometry().right() - w.center_pages.mapTo(w,C.QPoint()).x()), 6)
            self.assertLess(w.update_btn.x(), w.pin_button.x())
            bar.status_colors = {}

    def test_fps_follows_right_sidebar(self):
        w = self.w
        for width in (1500, 930, 780):
            w.resize(width, 750)
            for visible in (True, False, True):
                w.channel_panel_btn.setChecked(visible)
                QtTest.QTest.qWait(205)
                fps = w.fps_label
                self.assertTrue(fps.isVisibleTo(w))
                self.assertIs(fps.parentWidget(), w.title_strip)
                self.assertTrue(w.title_strip.rect().contains(fps.geometry()))
                self.assertTrue(0 <= w.pin_button.x() - fps.geometry().right() - 1 <= 8)
                self.assertGreaterEqual(fps.width(), fps.fontMetrics().horizontalAdvance("888 FPS"))
                if w.right_sidebar.isVisible():
                    self.assertLessEqual(abs(fps.mapTo(w,C.QPoint()).x()-w.right_sidebar.mapTo(w,C.QPoint()).x()), 6)
                else:
                    self.assertEqual(fps.width(), max(55, fps.fontMetrics().horizontalAdvance("888 FPS")+8))

    def test_header_switch_and_terminal(self):
        w = self.w
        w.resize(1500, 820)
        self.app.processEvents()
        self.assertIs(w.terminal_tools.parentWidget(), w.terminal_header)
        before = w.bottom_tabs.height()
        w.terminal_header.collapse(0)
        self.app.processEvents()
        self.assertLess(w.bottom_tabs.height(), before)
        w.terminal_header.collapse(0)
        with patch.object(w.can_panel, "discover"):
            if w.workbench_tabs.count() == 1:
                w.workbench_tabs.addTab("CAN")
            w.workbench_tabs.setCurrentIndex(1)
            self.app.processEvents()
            bar = w.workspace_strip.can_tabs
            self.assertTrue(bar.isVisible())
            self.assertEqual(w.connection_pages.currentIndex(), 1)
            self.assertTrue(w.can_panel.connection_box.isVisible())
            self.assertFalse(w.left_scroll.isVisible())
            self.assertTrue(all(not hasattr(page, "graph") for page in w.can_panel.motor_pages.values()))
            self.assertTrue(w.can_panel.pages.tabBar().isHidden())
            self.assertGreater(bar.count(), 1)
            bar.setCurrentIndex(1)
            self.assertEqual(w.can_panel.pages.currentIndex(), bar.tabData(1))
            w.workbench_tabs.setCurrentIndex(0)
            self.assertFalse(bar.isVisible())
        self.app.processEvents()
        for _ in range(4):
            w.channel_panel_btn.click()
            self.app.processEvents()
            if w.style().styleHint(W.QStyle.StyleHint.SH_Widget_Animate):
                self.assertIsNotNone(w.right_sidebar._slide_overlay)
        QtTest.QTest.qWait(260)
        self.assertIsNone(getattr(w.right_sidebar, "_slide_overlay", None))
        self.assertTrue(w.right_sidebar.isVisible())

    def test_send_history_success_only(self):
        w = self.w
        h = w.send_history
        w.send_edit.setPlainText("alpha")
        h.ending = r"\r\n"
        with patch.object(w, "_queue_send") as enqueue:
            w._send_data()
            enqueue.assert_called_once()
            complete = enqueue.call_args.kwargs["completed"]
            complete("partial", 2)
            self.assertEqual(h.entries, [])
            complete("sent", 7)
            self.assertEqual(len(h.entries), 1)
            w._send_data()
            enqueue.call_args.kwargs["completed"]("sent", 7)
            self.assertEqual(h.entries[0]["count"], 2)
            w.send_edit.setPlainText("draft")
            QtTest.QTest.keyClick(w.send_edit, C.Qt.Key.Key_Up)
            self.assertEqual(w.send_edit.toPlainText(), "alpha")
            QtTest.QTest.keyClick(w.send_edit, C.Qt.Key.Key_Down)
            self.assertEqual(w.send_edit.toPlainText(), "draft")
            self.assertEqual(enqueue.call_count, 2)
        self.assertTrue(h.path.is_file())
        self.assertNotIn("alpha", str(w._settings_snapshot()))
        h.enabled = False
        h.accept(h.capture())
        self.assertEqual(len(h.entries), 1)

    def test_history_popup_recall(self):
        w = self.w
        history = w.send_history
        history.browse()
        panel = self.app.activePopupWidget()
        self.assertTrue(panel)
        self.assertTrue(all(not b.isEnabled() for b in panel.findChildren(W.QPushButton)))
        panel.close()
        w.send_edit.setPlainText("sample")
        history.accept(history.capture())
        w.send_edit.clear()
        history.browse()
        panel = self.app.activePopupWidget()
        view = panel.findChild(W.QListWidget)
        with patch.object(w, "_send_data") as send:
            view.itemClicked.emit(view.item(0))
            self.assertEqual(w.send_edit.toPlainText(), "sample")
            send.assert_not_called()
        panel.close()

    def test_switch_preserves_panes_and_tabs(self):
        w = self.w
        w.resize(1550, 850)
        self.app.processEvents()
        old = w.right_sidebar.width(), w.bottom_tabs.height()
        with patch.object(w.can_panel, "discover"):
            w.workbench_tabs.setCurrentIndex(1)
            self.app.processEvents()
            bar = w.workspace_strip.can_tabs
            self.assertEqual(bar.count(), 3)
            self.assertEqual((w.right_sidebar.width(), w.bottom_tabs.height()), old)
            bar.setCurrentIndex(2)
            sub = w.can_panel.subpages
            sub.setCurrentIndex(1)
            target = w.can_panel.pages.currentWidget()
            bar.setCurrentIndex(0)
            bar.setCurrentIndex(2)
            self.assertIs(w.can_panel.pages.currentWidget(), target)
            w.workbench_tabs.setCurrentIndex(0)
            self.app.processEvents()
            self.assertEqual((w.right_sidebar.width(), w.bottom_tabs.height()), old)
        w.quick_connect.show_state("receiving", True, "live", "close", "waiting", False, True)
        self.assertEqual(len(w.workbench_tabs.status_colors), 2)
        self.assertTrue(w.quick_connect.pulse.state() == w.quick_connect.pulse.State.Running)

    def test_scaled_plateau_retains_samples_and_manual_width(self):
        panel = self.p
        panel.select_channels([0])
        x = np.arange(600, dtype=float)
        step = np.where(x % 80 < 40, 3., -3.)
        step[120] = np.nan
        with patch.object(panel.plot.viewport(), "devicePixelRatioF", return_value=2.125):
            panel.update_data(x, step[None, :], [True])
            curve = panel.curves[0]
            self.assertEqual(curve.opts["pen"].widthF(), 2.)
            np.testing.assert_array_equal(curve.getData()[1], step)
            self.assertEqual(curve.opts["connect"], "finite")
            panel.line_width = 1.
            panel.update_data(x, step[None, :], [True])
            self.assertEqual(curve.opts["pen"].widthF(), 1.)

    def test_sparse_plot_and_gap(self):
        from app.core.plot_sampling import sparse_edges
        b = self.w.buffer
        for x in [0, .001, .002, .003, 1., 1.001]:
            b.append(np.array([x, x*2],np.float32),x)
        t,v = sparse_edges(b, .0014, .0015, (0,1), None,None)
        np.testing.assert_array_equal(t,[.001,.002])
        self.assertIsNone(sparse_edges(b,.1,.2,(0,),None,None)[0])
        self.assertIsNone(b.snapshot_range(.0014,.0015)[0])
        p=self.p
        p.follow.setChecked(False)
        p.plot.setXRange(.0014,.0015,padding=0)
        self.w._update_plots_from_buffer()
        np.testing.assert_array_equal(p.curves[0].getData()[0],t)

    def test_readout_anchor_and_gap_after_live_pan(self):
        p, w = self.p, self.w
        p.follow.setChecked(False)
        p.auto_y.setChecked(False)
        p.readout.setChecked(True)
        for i in range(16):
            w.buffer.append(np.array([1 if i != 12 else np.nan, 2], np.float32), i / 1000)
        p.set_time_view(0, .007)
        w._update_plots_from_buffer()
        self.app.processEvents()
        label = p.readout_items[0]
        self.assertTrue(label.isVisible())
        self.assertEqual(p.curves[0].opts["connect"], "all")
        original = label.sceneBoundingRect().center()
        p.set_time_view(.008, .015)
        w._update_plots_from_buffer()
        self.app.processEvents()
        self.assertLess((original-label.sceneBoundingRect().center()).manhattanLength(), 1)
        self.assertEqual(p.curves[0].opts["connect"], "finite")
        self.assertFalse(p.curves[0].opts["skipFiniteCheck"])

    def test_zoom_edges_gap_readout_and_fit(self):
        w, p = self.w, self.p
        p.follow.setChecked(False)
        p.auto_y.setChecked(False)
        p.readout.setChecked(True)
        p.select_channels([0])
        for i in [*range(10), *range(30, 36)]:
            w.buffer.append(np.array([i, -i], np.float32), i / 1000)
        for width in (960, 1500):
            w.resize(width, 820)
            self.app.processEvents()
            for span in (6.5, 4.5, 3.5, 1.5, .5, .1):
                a, b = (3.5-span/2)/1000, (3.5+span/2)/1000
                p.set_time_view(a, b)
                w._update_plots_from_buffer()
                x, y = p.curves[0].getData()
                self.assertLessEqual(x[0], a)
                self.assertGreaterEqual(x[-1], b)
                raw, _ = w.buffer.snapshot_range(a, b)
                self.assertEqual(p.readout_items[0].isVisible(), raw is not None)
                if raw is not None:
                    self.assertTrue(p.readout_items[0].toPlainText().endswith(str(round(raw[-1]*1000))))
            p.fit()
            lo, hi = p.plot.viewRange()[1]
            self.assertTrue(3.4 < lo <= 3.45 and 3.55 <= hi < 3.6)
            p.set_time_view(.005, .034)
            w._update_plots_from_buffer()
            x, y = p.curves[0].getData()
            self.assertEqual(np.isnan(y).sum(), 1)
            self.assertTrue(.009 < x[np.isnan(y)][0] < .030)
            self.assertEqual(len(w.buffer.snapshot_range(.005, .034)[0]), 10)

    def test_downsample_preserves_gap(self):
        from app.core.plot_sampling import display_samples
        x = np.arange(10000) * .001
        x[5000:] += 1
        data = np.array([np.sin(x), np.cos(x)], dtype=np.float32)
        tx, values = display_samples(self.w.buffer, x[0], x[-1], (0, 1), x, data, 240)
        self.assertTrue(np.all(np.isnan(values).any(axis=1)))
        self.assertTrue(np.isfinite(data).all())
        self.assertLessEqual(tx.shape[-1], 240)

    def test_bursty_clock_is_not_a_series_of_dropouts(self):
        from app.core.plot_sampling import display_samples
        steps = np.tile([.00002] * 15 + [.0157], 128)
        steps[1023] = .3
        x = steps.cumsum()
        data = np.sin(x)[None, :]
        tx, values = display_samples(self.w.buffer, x[0], x[-1], (0,), x, data, 4096)
        gaps = tx[np.isnan(values[0])]
        self.assertEqual(len(gaps), 1)
        self.assertTrue(x[1022] < gaps[0] < x[1023])

    def test_layouts(self):
        from app.ui.dock_layout import arrange
        w=self.w
        for mode in (3,0,2,1,3):
            w.resize(1440 if mode%2 else 920,780)
            arrange(w,mode)
            self.app.processEvents()
            self.assertEqual(w.upper_split.count(),1+mode.bit_count())
            self.assertTrue(w.workspace_corner.isVisible())
            self.assertTrue(w.header_tabs.isVisible())
            if w.width() >= 1440:
                self.assertTrue(w.title_strip.isAncestorOf(w.header_tabs))
            else:
                # In a narrow layout the whole strip moves together below the title.
                self.assertIs(w.header_tabs.parentWidget(), w.workspace_strip)
                self.assertIs(w.workspace_corner.parentWidget(), w.workspace_strip)
                y = w.workspace_strip.mapTo(w, C.QPoint()).y()
                self.assertIn(y, (0, w.title_strip.height()))
                self.assertTrue(w.header_tabs.rect().contains(w.header_tabs.tabRect(w.header_tabs.currentIndex())))
                self.assertLess(w.ws_add_btn.geometry().right(), w.workspace_corner.x())
        w._add_workspace()
        self.assertEqual(w.workspace_tabs.count(),w.header_tabs.count())
        w.header_tabs.setCurrentIndex(0)
        self.assertEqual(w.workspace_tabs.currentIndex(),0)
        w._open_plugin_details(W.QWidget())
        self.assertFalse(w.workspace_tabs.isVisible())
        w._close_plugin_details()
        self.assertTrue(w.workspace_tabs.isVisible())

    @staticmethod
    def visible_cross(bar, button):
        # Inspect the rendered diagonal strokes rather than the icon property.
        image = bar.grab(button.geometry()).toImage()
        center = image.width() / 2
        radius = round(3 * image.devicePixelRatio())
        def light(x, y):
            return image.pixelColor(int(center+x), int(center+y)).lightness()
        background = light(0, radius)
        return all(abs(light(x, y)-background) > 24
                   for x,y in ((-radius,-radius),(radius,-radius),(radius,radius),(-radius,radius)))

    def test_hover_and_close_follow_one_page(self):
        w = self.w
        w.resize(1700, 820)
        w._add_workspace()
        w._add_workspace()
        self.app.processEvents()
        tabs = w.header_tabs
        buttons = [tabs.tabButton(i, tabs.ButtonPosition.RightSide) for i in range(3)]
        for i in (0, 1, 2, 0, 2, 1):
            QtTest.QTest.mouseMove(tabs, tabs.tabRect(i).center())
            self.assertEqual(tabs.hover_index, i)
            self.assertEqual([j for j,b in enumerate(buttons) if self.visible_cross(tabs, b)], [i])
        QtTest.QTest.mouseMove(buttons[1], buttons[1].rect().center())
        QtTest.QTest.qWait(155)
        self.assertEqual(buttons[1].fade.currentValue(), 1.)
        self.assertEqual(tabs.hover_index, 1)
        QtTest.QTest.mouseMove(w, C.QPoint(1, 1))
        self.assertEqual(tabs.hover_index, -1)
        self.assertTrue(not any(self.visible_cross(tabs,b) for b in buttons))

    def test_disabled_cross_and_adaptive_project(self):
        w = self.w
        w.resize(1600, 800)
        w._add_workspace()
        w._add_workspace()
        self.app.processEvents()
        bar = w.header_tabs
        w.workspaces[1]["locked"] = True
        w._sync_header_tabs()
        QtTest.QTest.mouseMove(bar, bar.tabRect(1).center())
        button = bar.tabButton(1, bar.ButtonPosition.RightSide)
        self.assertFalse(button.isEnabled())
        self.assertTrue(self.visible_cross(bar, button))
        w._close_workspace(1)
        self.assertEqual(bar.count(), 3)
        w.project_caption.setToolTip("Demo")
        w._align_header()
        short_version = w.update_btn.x()
        w.project_caption.setToolTip("long project name " * 5)
        w._align_header()
        self.app.processEvents()
        self.assertGreater(w.update_btn.x(), short_version)
        self.assertTrue(w.project_btn.rect().contains(w.project_caption.geometry()))

    def test_shared_indicator_animation(self):
        w = self.w
        w.resize(1600, 820)
        w._add_workspace()
        self.app.processEvents()

        def switch(bar):
            origin = bar.tabRect(bar.currentIndex()).left()
            target = 1 - bar.currentIndex()
            bar.setCurrentIndex(target)
            end = bar.tabRect(target).left()
            self.assertEqual(bar.motion.state(), C.QAbstractAnimation.State.Running)
            bar.motion.setCurrentTime(55)
            mid = bar.indicator_rect(target).left()
            self.assertTrue(min(origin, end) < mid < max(origin, end))
            bar.motion.setCurrentTime(bar.motion.duration())
            self.assertEqual(bar.indicator_rect(target), bar.tabRect(target))

        QtTest.QTest.qWait(200)
        switch(w.header_tabs)
        switch(w.data_tabs)
        switch(w.bottom_tabs.tabBar())
        with patch.object(w.can_panel, "discover"):
            w.workbench_tabs.setCurrentIndex(1)
            QtTest.QTest.qWait(210)
            switch(w.workspace_strip.can_tabs)
            switch(w.can_panel.subpages)
            w.workspace_strip.can_tabs.setCurrentIndex(2)
            switch(w.can_panel.subpages)

    def test_subpage_indicator_after_group_switch(self):
        w = self.w
        w.resize(1500, 820)
        with patch.object(w.can_panel, "discover"):
            w.workbench_tabs.setCurrentIndex(1)
            bar = w.workspace_strip.can_tabs
            for group, index in ((1,1), (2,0), (1,1), (2,1), (1,0)):
                bar.setCurrentIndex(group)
                sub = w.can_panel.subpages
                sub.setCurrentIndex(index)
                QtTest.QTest.qWait(210)
                self.assertEqual(sub.tabData(index), w.can_panel.pages.currentIndex())
                image = sub.grab().toImage()
                dpr = image.devicePixelRatio()
                for i in range(sub.count()):
                    x = round(sub.tabRect(i).center().x()*dpr)
                    color = image.pixelColor(x, round((sub.height()-2)*dpr))
                    self.assertEqual(color.name().lower() == sub.property("accent").lower(), i == index)

    def test_page_strip_tracks_sidebar_and_hover(self):
        w = self.w
        w.resize(1550, 820)
        w.ws_add_btn.click()
        w.ws_add_btn.click()
        self.app.processEvents()
        bar = w.header_tabs
        left = lambda item: item.mapTo(w, C.QPoint()).x()
        self.assertLessEqual(abs(left(w.workbench_tabs) - left(w.center_pages)), 2)
        self.assertLess(abs(left(w.workspace_corner) + w.workspace_corner.width() - left(w.right_sidebar)), 8)
        self.assertLess(abs(left(w.ws_add_btn) - left(bar) - bar.tabRect(2).right()), 6)
        close = bar.tabButton(1, bar.ButtonPosition.RightSide)
        QtTest.QTest.mouseMove(bar, bar.tabRect(0).center())
        self.assertFalse(self.visible_cross(bar,close))
        QtTest.QTest.mouseMove(bar, bar.tabRect(1).center())
        self.assertTrue(self.visible_cross(bar,close))
        QtTest.QTest.mouseClick(close, C.Qt.MouseButton.LeftButton)
        self.assertEqual(bar.count(), 2)
        w._populate_pages()
        w.page_list.menu().actions()[0].trigger()
        self.assertEqual(w.current_workspace, 0)
        w.lock_btn.click()
        w._close_workspace(0)
        self.assertEqual(bar.count(), 2)
        w.channel_panel_btn.click()
        self.app.processEvents()
        self.assertFalse(w.right_sidebar.isVisible())
        gap = left(w.fps_label) - left(w.workspace_corner) - w.workspace_corner.width()
        self.assertTrue(0 <= gap <= 8, gap)
        w.left_toggle.click()
        self.assertFalse(w.sidebar.isVisible())
        w.connection_btn.click()
        self.assertTrue(w.sidebar.isVisible())
        self.assertIn(w.pause_btn, w.workspace_menu.actions())
        self.assertIn(w.clear_btn, w.workspace_menu.actions())

    def test_shared_color_picker_roundtrip(self):
        from app.ui import scope_tools
        from infinilog import COLORS
        w = self.w
        w._add_workspace()
        form = scope_tools.MathSourceForm(w)
        self.addCleanup(form.deleteLater)
        seen = []

        def click_swatch():
            dialog = W.QApplication.activeModalWidget()
            if not dialog:
                return
            try:
                field = dialog.findChild(W.QLineEdit, "colorHex")
                buttons = dialog.findChildren(W.QToolButton)
                if field is None or len(buttons) != len(COLORS):
                    return
                field.setText("#wrong")
                box = dialog.findChild(W.QDialogButtonBox)
                ok = next(b for b in box.buttons() if box.buttonRole(b) == box.ButtonRole.AcceptRole)
                seen.append(not ok.isEnabled())
                buttons[4].click()
                buttons[4].click()
                seen.append(buttons[4].isChecked() and field.text() == COLORS[4])
                ok.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        old = self.p.curves[0]
        C.QTimer.singleShot(30, click_swatch)
        w._choose_channel_color(0)
        self.assertIs(old, self.p.curves[0])
        self.assertEqual(old.opts["pen"].color().name(), COLORS[4])
        self.assertTrue(all(p.channel_colors[0] == COLORS[4] for p in w._all_panels()))
        form.a.setCurrentIndex(1)
        self.assertEqual(form.color.text(), w.channel_palette[1])
        C.QTimer.singleShot(30, click_swatch)
        form.choose_color()
        self.assertEqual(seen, [True]*4)
        form.a.setCurrentIndex(0)
        form.a.setCurrentIndex(1)
        self.assertEqual(form.color.text(), COLORS[4])
        C.QTimer.singleShot(30, lambda: W.QApplication.activeModalWidget().reject())
        w._choose_channel_color(1)
        self.assertNotEqual(w.channel_palette[1], COLORS[4])
        scope_tools.configure(w.panels[0], [form.spec()])
        self.assertTrue(w._save_now())
        with patch.object(MainWindow, "_refresh_ports"):
            copy = MainWindow(str(w.config_path))
        self.addCleanup(copy.close)
        self.assertEqual(copy.channel_palette[0], COLORS[4])
        self.assertEqual(copy.panels[0].extra[0].opts["pen"].color().name(), COLORS[4])

    def test_math_form_and_visible_bar(self):
        from app.ui import scope_tools
        w, p = self.w, self.p
        for i in range(6):
            w.buffer.append(np.array([3*i, i], np.float32), float(i))
        form = scope_tools.MathSourceForm(w)
        self.addCleanup(form.deleteLater)
        form.name.setText("Delta")
        form.unit.setText("u")
        form.b.setCurrentIndex(2)
        form.display.setCurrentIndex(1)
        form.set_color("#ff9955")
        form.refresh()
        self.assertIn("10 u", form.preview.text())
        scope_tools.configure(p, [form.spec()])
        p.set_time_view(1, 3.2)
        w._update_plots_from_buffer()
        self.assertEqual(list(p.bars.opts["height"]), [6])
        self.assertEqual(p.extra[0].opts["pen"].color().name(), "#ff9955")
        self.assertEqual(scope_tools.label(p.to_dict()["sources"][0]), "Delta u")
        self.assertFalse(p.extra[0].isVisible())
        scope_tools.configure(p, [])
        self.assertFalse(p.bars.isVisible())

    def test_overflow_and_menu_refresh(self):
        w, p = self.w, self.p
        for _ in range(4):
            w._add_workspace()
        for width in (800, 640, 1450):
            w.resize(width, 720)
            self.app.processEvents()
            w._populate_pages()
            for index in (0, 4, 2):
                w.page_list.menu().actions()[index].trigger()
                self.app.processEvents()
                self.assertEqual(w.current_workspace, index)
                self.assertTrue(w.header_tabs.isTabVisible(index))
                self.assertTrue(w.header_tabs.rect().contains(w.header_tabs.tabRect(index)))
                self.assertEqual(w.header_tabs.currentIndex(), index)
                self.assertLess(w.ws_add_btn.geometry().right(), w.workspace_corner.x())
        self.assertFalse(p._menu_actions)
        p.channel_menu.aboutToShow.emit()
        self.assertEqual(len(p.menu_actions), 2)
        p.select_channels([0])
        p.channel_menu.aboutToShow.emit()
        self.assertFalse(p.menu_actions[1].defaultWidget().findChildren(W.QCheckBox)[0].isChecked())
        with patch.object(w, "_check_update") as check:
            w.update_btn.click()
            check.assert_called_once()

    def test_terminal_frames(self):
        from infinilog import terminal_frames, JF_TAIL
        events=[(1,"RX",b"12"),(2,"TX",b"a"),(3,"RX",b"3\r\nnext")]
        self.assertEqual(terminal_frames(events,b"\n"),[(1,"RX",b"123"),(2,"TX",b"a")])
        self.assertEqual(terminal_frames([(0,"RX",b"1234"+JF_TAIL[:2]),(1,"RX",JF_TAIL[2:])],JF_TAIL),
                         [(0,"RX",b"1234"+JF_TAIL)])

    def test_save_reading_options(self):
        import json
        w=self.w
        w.readout_opacity=40
        w.separate_readings=True
        self.p.readout_layout.positions["0"]=[.25,.5]
        self.assertTrue(w._save_now())
        state=json.loads(Path(w.config_path).read_text("utf8"))
        self.assertEqual(state["readout_opacity"],40)
        self.assertEqual(state["workspaces"][0]["panels"][0]["reading_positions"]["0"],[.25,.5])

    def test_math_endpoint_and_terminal_boundary(self):
        from app.ui import scope_tools
        w,p=self.w,self.p
        w.resize(1480,820)
        self.app.processEvents()
        ws=w._active_ws()
        ws["host"].setMinimumHeight(1500)
        w.main_split.splitterMoved.emit(300,1)
        self.app.processEvents()
        self.assertEqual(ws["host"].height(),ws["scroll"].viewport().height())
        self.assertEqual(w._title_hit(w.title_strip.rect().center()),2)
        for i in range(4):
            w.buffer.append(np.array([i*3,i],np.float32),float(i))
        scope_tools.configure(p,[dict(kind="math",a=0,b=1,scale=1,offset=0,unit="u")])
        p.readout.setChecked(True)
        p.follow.setChecked(False)
        p.plot.setXRange(0,2.2,padding=0)
        w._update_plots_from_buffer()
        self.assertTrue(p.readout_items[-1].toPlainText().endswith("4"))
        scope_tools.configure(p,[])
        self.assertNotIn(-1,p.readout_items)
