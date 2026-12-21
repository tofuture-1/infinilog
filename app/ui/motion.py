"""Right handed, body-to-world orientation. Internal angles are radians."""
import math

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets


def rotation(roll, pitch, yaw):
    a, b, c = map(math.cos, (roll, pitch, yaw))
    x, y, z = map(math.sin, (roll, pitch, yaw))
    return np.array([[b*c, x*y*c-a*z, a*y*c+x*z],
                     [b*z, x*y*z+a*c, a*y*z-x*c], [-y, x*b, a*b]])


def quaternion(values):
    q = np.asarray(values, dtype=float)
    length = np.linalg.norm(q)
    if length < 1e-8 or not math.isfinite(length):
        raise ValueError("Invalid quaternion")
    w, x, y, z = q / length
    return np.array([[1-2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
                     [2*(x*y+w*z), 1-2*(x*x+z*z), 2*(y*z-w*x)],
                     [2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y)]])


def angles(matrix):
    return np.array([math.atan2(matrix[2,1], matrix[2,2]),
                     math.asin(float(np.clip(-matrix[2,0], -1, 1))),
                     math.atan2(matrix[1,0], matrix[0,0])])


def fuse(times, rows, state, degrees, gravity):
    """Complementary gravity correction in body coordinates with gyro integration."""
    last, matrix = state
    for stamp, sample in zip(times, rows.T):
        ax, ay, az, gx, gy, gz = map(float, sample)
        norm = math.hypot(ax, ay, az)
        if not all(map(math.isfinite, sample)):
            last = None
            continue
        if last is None or stamp <= last or stamp-last > 0.25:
            if norm < 1e-7:
                last = None
                continue
            matrix = rotation(math.atan2(ay, az), math.atan2(-ax, math.hypot(ay, az)), 0)
        else:
            dt = float(stamp-last)
            if degrees:
                gx, gy, gz = map(math.radians, (gx, gy, gz))
            if 0.85 * gravity < norm < 1.15 * gravity:
                x, y, z = matrix[2]
                gx += 2 * (ay*z-az*y)/norm
                gy += 2 * (az*x-ax*z)/norm
                gz += 2 * (ax*y-ay*x)/norm
            matrix = matrix @ rotation(gx*dt, gy*dt, gz*dt)
        last = stamp
    return last, matrix


_CORNERS = np.array([[x, y, z] for z in (-.14, .14)
                     for x, y in ((-.85, -.52), (.85, -.52), (.85, .52), (-.85, .52))])
_GRID = np.array([v for t in np.linspace(-1, 1, 9)
                  for v in ((t, -1, 0), (t, 1, 0), (-1, t, 0), (1, t, 0))])


class SpatialView(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(110, 78)
        self.matrix = np.eye(3)
        self.vector = None
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.trail = []
        self.planar = False
        self.apply_skin(("#779FDF","#111925","#30415a","#0e151f"))
        self.reset_camera()

    def apply_skin(self, skin):
        accent, surface, edge, background = skin
        self.background = QtGui.QColor(background)
        self.light = self.background.lightness() > 150
        self.grid_color = QtGui.QColor(edge)
        self.accent = QtGui.QColor(accent)
        self.outline = self.accent.darker(130) if self.light else self.accent.lighter(135)
        self.update()

    def reset_camera(self):
        self.camera = [.78, -.55]
        self.scale = 1.
        self.pan = QtCore.QPointF()
        self.anchor = None
        self.update()

    def mousePressEvent(self, event):
        if event.button() in (QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.MiddleButton):
            self.anchor = event.position()
            self.panning = event.button() == QtCore.Qt.MouseButton.MiddleButton
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseReleaseEvent(self, event):
        self.anchor = None
        self.unsetCursor()

    def mouseMoveEvent(self, event):
        if event.buttons() and self.anchor is not None:
            delta = event.position() - self.anchor
            self.anchor = event.position()
            if self.panning:
                self.pan += delta
            else:
                self.camera[0] += delta.y()/100
                self.camera[1] += delta.x()/100
            self.update()

    def mouseDoubleClickEvent(self, event):
        self.reset_camera()
        self.unsetCursor()

    def wheelEvent(self, event):
        self.scale = min(4, max(.25, self.scale * (1.12 if event.angleDelta().y() > 0 else 1/1.12)))
        self.update()

    def _draw_xy(self, painter):
        center = QtCore.QPointF(self.width()/2, self.height()/2) + self.pan
        radius = max(10, min(self.width(), self.height())/2 - 19) * self.scale
        v = self.matrix[:, 0] if self.vector is None else self.vector
        extent = max(1., *(math.hypot(*a[:2]) for a in [v, *self.trail]))

        def point(a):
            return center + QtCore.QPointF(a[0], -a[1]) * (radius / extent)

        painter.setPen(QtGui.QPen(self.grid_color, 1))
        for ratio in (.5, 1.):
            painter.drawEllipse(center, radius*ratio, radius*ratio)
        for delta in (QtCore.QPointF(radius, 0), QtCore.QPointF(0, radius)):
            painter.drawLine(center-delta, center+delta)
        painter.setPen(self.outline)
        painter.drawText(center + QtCore.QPointF(radius+2, 4), "X")
        painter.drawText(center - QtCore.QPointF(4, radius+3), "Y")
        if len(self.trail) > 1:
            painter.setPen(QtGui.QPen(self.outline, 1.5))
            painter.drawPolyline(QtGui.QPolygonF([point(a) for a in self.trail]))
        painter.setPen(QtGui.QPen(self.accent, 3))
        painter.drawLine(center, point(v))
        painter.drawEllipse(point(v), 3, 3)
        label = "—" if math.hypot(*v[:2]) < 1e-8 else f"{math.degrees(math.atan2(v[1], v[0])):.1f}°"
        painter.drawText(6, painter.fontMetrics().height(), label)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.background)
        if self.planar:
            self._draw_xy(painter)
            painter.end()
            return
        view = rotation(self.camera[0], 0, self.camera[1])
        # Fit the projected geometry, including axis labels and the acceleration trail.
        board = self.vector is None
        axes = self.matrix * (.78 if board else 1.)
        corners = _CORNERS @ self.matrix.T if board else None
        grid = .73 if board else 1.
        bounds = [np.zeros(3), *axes.T, *([x,y,0] for x in (-grid,grid) for y in (-grid,grid))]
        bounds.extend(corners if board else [self.vector,*self.trail])
        view_space = np.asarray(bounds) @ view.T
        projected = view_space[:, [0, 2]]
        low, high = projected.min(axis=0), projected.max(axis=0)
        cx, cz = (low+high)/2
        margin = max(12,painter.fontMetrics().height())
        size = self.scale * min((self.width()-2*margin)/max(.01,high[0]-low[0]),
                                (self.height()-2*margin)/max(.01,high[1]-low[1]))
        painter.translate(self.width()/2-cx*size+self.pan.x(), self.height()/2+cz*size+self.pan.y())
        def points(coords):
            return [QtCore.QPointF(x, y) for x, y in (coords * (size, -size)).tolist()]

        screen = points(projected)
        origin = screen[0]
        painter.setPen(QtGui.QPen(self.grid_color, 1))
        painter.drawLines(points((_GRID @ view[[0, 2]].T) * grid))
        if self.vector is None:
            faces = [(0,1,2,3),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7)]
            for face in sorted(faces, key=lambda f: -sum(view_space[8+i, 1] for i in f)):
                painter.setPen(self.outline)
                painter.setBrush(self.accent if face[0]==4 else self.accent.darker(155))
                painter.drawPolygon(QtGui.QPolygonF([screen[8+i] for i in face]))
        for i, color in enumerate(("#c73544","#00835f","#2559ba") if self.light else ("#ff7979","#56dca3","#85bafa")):
            end = screen[1+i]
            painter.setPen(QtGui.QPen(QtGui.QColor(color), 2))
            painter.drawLine(origin, end)
            painter.drawText(end, "XYZ"[i])
        if self.vector is not None:
            painter.setPen(QtGui.QPen(QtGui.QColor("#94783f"), 1))
            painter.drawPolyline(QtGui.QPolygonF(screen[9:]))
            painter.setPen(QtGui.QPen(QtGui.QColor("#bd6500" if self.light else "#ffd476"), 3))
            painter.drawLine(origin, screen[8])
            painter.drawEllipse(screen[8], 4, 4)
        painter.end()
