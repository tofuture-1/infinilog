"""Regression tests for zoomed, batched chart timestamps."""
import unittest

import numpy as np

from PySide6 import QtCore, QtGui, QtTest
from tests import test_v154
from app.core.acquisition import ChannelBuffer
from app.core.plot_sampling import sparse_edges


class ZoomCadenceTests(unittest.TestCase):
    def setUp(self):
        steps = np.tile([.00002] * 15 + [.0157], 50)
        steps[511] = .3
        self.x = steps.cumsum()
        self.buffer = ChannelBuffer(1, capacity=600)
        for i, timestamp in enumerate(self.x):
            value = np.nan if i == 466 else np.sin(i)
            self.buffer.append(np.array([value], np.float32), timestamp)

    def view(self, lo, hi):
        x, y = self.buffer.snapshot_range(lo, hi)
        return sparse_edges(self.buffer, lo, hi, (0,), x, y)

    def test_zoom_and_between_batches(self):
        for i in (319, 607, 783):
            left, right = self.x[i - 1:i + 1]
            for lo, hi in ((self.x[i - 5], self.x[i + 6]),
                           (left + .001, right - .001)):
                x, y = self.view(lo, hi)
                self.assertIsNotNone(x)
                self.assertTrue(np.isfinite(y).all())
                self.assertLessEqual(x[0], left)
                self.assertGreaterEqual(x[-1], right)

    def test_pause_and_invalid_sample(self):
        x, y = self.view(self.x[505], self.x[516])
        self.assertEqual(np.isnan(y).sum(), 1)
        self.assertIsNone(self.view(self.x[510] + .01, self.x[511] - .01)[0])
        x, y = self.view(self.x[461], self.x[472])
        np.testing.assert_array_equal(x[np.isnan(y[0])], [self.x[466]])

    def test_wrapped_time_context(self):
        for index in (200, 300, 599, 600, 799):
            nearby = self.buffer.nearby_timestamps(self.x[index], 80)
            start = min(max(index - 40, 200), 720)
            np.testing.assert_array_equal(nearby, self.x[start:start + 80])


class ScopeGridTests(unittest.TestCase):
    setUpClass = classmethod(test_v154.ChannelSettingsTests.setUpClass.__func__)
    setUp = test_v154.ChannelSettingsTests.setUp

    def test_grid_stays_put(self):
        plot = self.p.plot
        self.p.follow.setChecked(False)
        self.p.auto_y.setChecked(False)
        self.assertFalse(plot.getAxis('right').isVisible())
        self.assertTrue(plot.getAxis('left').isVisible())
        for width in (1250, 970):
            self.w.resize(width, 720)
            QtTest.QTest.qWait(180)
            positions = []
            for x, y in [((0, 10), (-2, 2)), ((1.543, 1.545), (-11000, 18490)),
                         ((1.544, 1.546), (-.01, .0002))]:
                plot.setRange(xRange=x, yRange=y, padding=0)
                QtTest.QTest.qWait(60)
                anchors = []
                for side, bounds in [('bottom', x), ('left', y[::-1])]:
                    axis = plot.getAxis(side)
                    length = axis.size().width() if side == 'bottom' else axis.size().height()
                    ticks = axis.divisions_for_view(length)
                    self.assertEqual(len(ticks), 11)
                    anchors.extend(at for at, value in ticks)
                    np.testing.assert_allclose([value for at, value in ticks],
                                               np.linspace(*bounds, 11), atol=1e-10)
                positions.append(anchors)
            np.testing.assert_allclose(positions[0], positions[1])
            np.testing.assert_allclose(positions[1], positions[2])
        plot._toggle_grid(False)
        self.assertFalse(plot.getAxis("left").grid)
        plot._toggle_grid(True)
        self.assertTrue(plot.getAxis("left").grid)
        self.assertFalse(plot.getAxis("top").grid)

    def test_axis_wheel(self):
        plot = self.p.plot
        self.p.follow.setChecked(False)
        self.p.auto_y.setChecked(False)
        QtTest.QTest.qWait(160)
        rect = plot.getViewBox().sceneBoundingRect()
        for index, point in enumerate([QtCore.QPointF(rect.center().x(), rect.bottom()+9),
                                       QtCore.QPointF(rect.left()-9, rect.center().y())]):
            pos = plot.mapFromScene(point)
            before = np.diff(plot.viewRange()).ravel()
            event = QtGui.QWheelEvent(pos, plot.mapToGlobal(pos), QtCore.QPoint(),
                                      QtCore.QPoint(0, 120), QtCore.Qt.NoButton,
                                      QtCore.Qt.NoModifier, QtCore.Qt.ScrollUpdate, False)
            plot.wheelEvent(event)
            after = np.diff(plot.viewRange()).ravel()
            self.assertLess(after[index], before[index])
            self.assertAlmostEqual(after[1-index], before[1-index])
