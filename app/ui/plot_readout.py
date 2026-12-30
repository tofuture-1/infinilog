"""Plot-local, normalized positions for floating readings."""
from PySide6 import QtCore as C


class ReadoutLayout(C.QObject):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.positions = {}
        self.separate = False
        self.drag = None
        panel.plot.viewport().installEventFilter(self)
        panel.plot.getViewBox().sigResized.connect(self.arrange)

    def restore(self, positions):
        if isinstance(positions, dict):
            for key, point in positions.items():
                if (isinstance(point, list) and len(point) == 2 and
                        all(isinstance(v, (float, int)) and 0 <= v <= 1 for v in point)):
                    self.positions[str(key)] = point

    def arrange(self, *_):
        p = self.panel
        vb = p.plot.getViewBox()
        area = vb.sceneBoundingRect().adjusted(5, 5, -5, -5)
        items = [(k, v) for k, v in p.readout_items.items() if v.isVisible()]
        if not items or not area.isValid():
            return
        width = max(v.boundingRect().width() for _, v in items)
        step = max(v.boundingRect().height() for _, v in items)
        if step <= 0:
            return
        # Choose the most legible grid that actually fits inside the plot.
        # Scaling is local to the overlay and never changes the data transform.
        count = len(items)
        per_column = min(count, max(1, int(area.height() / step)))
        columns = (count + per_column - 1) // per_column
        scale = 1.
        if columns * (width + 4) - 4 > area.width() or step > area.height():
            for cols in range(1, count + 1):
                rows = (count + cols - 1) // cols
                fit = min(area.width() / (cols * (width + 4) - 4), area.height() / (rows * step))
                if cols == 1 or fit > scale:
                    scale, columns, per_column = fit, cols, rows
            scale = min(1., scale)
        width *= scale
        step *= scale
        pitch = width + 4 * scale
        for n, (k, item) in enumerate(items):
            if item.scale() != scale:
                item.setScale(scale)
            column, row = divmod(n, per_column)
            key = str(k) if self.separate else "group"
            extent = width if self.separate else columns * pitch - 4 * scale
            dx = max(0., area.width() - extent)
            dy = max(0., area.height() - step * (1 if self.separate else min(len(items),per_column)))
            default = (max(0.,1-column * pitch/max(1,dx)),min(1.,row*step/max(1,dy)))
            u,v = self.positions.get(key, default if self.separate else (1.,0.))
            y = area.top() + v * dy + step/2 + (0 if self.separate else row*step)
            x = area.left() + extent + u * dx - (0 if self.separate else column * pitch)
            item.setPos(vb.mapFromScene(C.QPointF(x, y)))
            if self.drag is not None and self.drag[0] == key:
                self.origin = (u, v, max(1, dx), max(1, dy))

    def eventFilter(self, obj, event):
        E = C.QEvent.Type
        B = C.Qt.MouseButton
        kind = event.type()
        if self.drag is not None:
            if kind == E.MouseMove:
                key, pos = self.drag
                delta = event.position() - pos
                u, v, w, h = self.base
                self.positions[key] = [max(0., min(1., a)) for a in (u+delta.x()/w, v+delta.y()/h)]
                self.arrange()
                return True
            if kind in (E.MouseButtonRelease, E.Hide, E.UngrabMouse):
                self.drag = None
                self.panel.changed.emit()
                return kind == E.MouseButtonRelease
        if kind not in (E.MouseButtonPress, E.MouseButtonDblClick):
            return False
        reset = kind == E.MouseButtonDblClick
        if event.button() != B.MiddleButton:
            return False
        scene = self.panel.plot.mapToScene(event.position().toPoint())
        for i, item in self.panel.readout_items.items():
            if item.isVisible() and item.sceneBoundingRect().contains(scene):
                key = str(i) if self.separate else "group"
                if reset:
                    self.positions.pop(key, None)
                    self.panel.changed.emit()
                    self.arrange()
                else:
                    self.drag = key, event.position()
                    self.arrange()
                    self.base = self.origin
                return True
        return False
