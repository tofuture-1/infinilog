"""Keep the same live widgets when changing the terminal span."""
from PySide6 import QtCore as C, QtWidgets as W, QtGui as G
from app.ui.localization import tr


def choices():
    return [tr("仅工作区下方", "Below workspace"), tr("左栏和工作区下方", "Below left and center"),
            tr("工作区和右栏下方", "Below center and right"), tr("横跨整个底部", "Full width")]


class DockPreview(W.QRubberBand):
    tint = G.QColor("#779fdf")

    def paintEvent(self, event):
        painter = G.QPainter(self)
        wash = G.QColor(self.tint)
        wash.setAlpha(22)
        painter.fillRect(self.rect(), wash)
        painter.setPen(self.tint)
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()


class TerminalGrip(W.QToolButton):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setFixedSize(30, 26)
        self.setAccessibleName(tr("底栏布局", "Bottom layout"))
        self.setCursor(C.Qt.CursorShape.OpenHandCursor)
        self.target = None
        self.setToolTip(tr("拖动调整终端宽度，单击选择布局", "Drag to dock or click to choose a layout"))
        self.clicked.connect(self.choose)
        self.origin = None
        self.preview = DockPreview(W.QRubberBand.Shape.Rectangle, main)
        self.preview.setAttribute(C.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        main.installEventFilter(self)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        painter.setPen(C.Qt.PenStyle.NoPen)
        painter.setBrush(self.palette().buttonText())
        for x in (-3, 3):
            for y in (-5, 0, 5):
                painter.drawEllipse(C.QPointF(self.width()/2+x, self.height()/2+y), 1.4, 1.4)
        painter.end()

    def cancel(self):
        self.origin = self.target = None
        self.preview.hide()
        self.setDown(False)
        self.setCursor(C.Qt.CursorShape.OpenHandCursor)

    def eventFilter(self, obj, ev):
        if self.origin is not None and ev.type() in (
            C.QEvent.Type.WindowDeactivate, C.QEvent.Type.Resize, C.QEvent.Type.Hide
        ):
            self.cancel()
        return False

    def hideEvent(self, ev):
        self.cancel()
        super().hideEvent(ev)

    def keyPressEvent(self, ev):
        if ev.key() == C.Qt.Key.Key_Escape and self.origin is not None:
            self.cancel()
            return
        super().keyPressEvent(ev)

    def choose(self):
        menu = W.QMenu(self)
        for i, label in enumerate(choices()):
            a = menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.main.dock_mode == i)
            a.triggered.connect(lambda _, k=i: arrange(self.main,k))
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        menu.deleteLater()

    def mousePressEvent(self, ev):
        if ev.button() == C.Qt.MouseButton.LeftButton:
            self.origin = ev.globalPosition()
            self.setFocus()
            self.setCursor(C.Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(ev)

    def destination(self, point):
        m = self.main
        area = m.top_split
        local = area.mapFromGlobal(point)
        if not area.rect().contains(local):
            return -1
        return (1, 0, 3, 2)[min(3, 4 * local.x() // max(1, area.width()))]

    def mouseMoveEvent(self, ev):
        if self.origin is None:
            return
        if not ev.buttons() & C.Qt.MouseButton.LeftButton:
            self.cancel()
            return
        if self.target is None and (ev.globalPosition() - self.origin).manhattanLength() < W.QApplication.startDragDistance():
            return
        self.target = self.destination(ev.globalPosition().toPoint())
        if self.target < 0:
            self.preview.hide()
            return
        m = self.main
        area = m.top_split
        rect = C.QRect(area.mapTo(m, C.QPoint()), area.size())
        rect.setTop(m.bottom_tabs.mapTo(m, C.QPoint()).y())
        if not self.target & 1 and m.sidebar.isVisible():
            rect.setLeft(m.sidebar.mapTo(m, C.QPoint()).x() + m.sidebar.width() + area.handleWidth())
        if not self.target & 2 and m.right_sidebar.isVisible():
            rect.setRight(m.right_sidebar.mapTo(m, C.QPoint()).x() - area.handleWidth() - 1)
        self.preview.setGeometry(rect)
        self.preview.show()
        self.preview.raise_()

    def mouseReleaseEvent(self, ev):
        if ev.button() != C.Qt.MouseButton.LeftButton:
            return
        if self.origin is None:
            self.setDown(False)
            return
        if self.target is None:
            self.origin = None
            self.setCursor(C.Qt.CursorShape.OpenHandCursor)
            super().mouseReleaseEvent(ev)
            return
        target = self.destination(ev.globalPosition().toPoint())
        self.cancel()
        if target >= 0 and target != self.main.dock_mode:
            arrange(self.main, target)


def arrange(m, mode):
    if type(mode) is not int or mode not in range(4):
        mode = 0
    outer, horizontal, vertical = m.top_split, m.upper_split, m.main_split
    sizes = vertical.sizes()
    left, right = m.sidebar, m.right_sidebar
    hidden = left.isHidden() and m.isVisible()
    widths = {left: max(265, left.width()) if m.isVisible() else 275, right:m.channel_width}
    m.dock_mode = mode
    outer.setUpdatesEnabled(False)
    try:
        for side, flag in ((left,1),(right,2)):
            target = horizontal if mode & flag else outer
            target.insertWidget(0 if side == left else target.count(), side)
        for splitter in (outer,horizontal):
            widgets = [splitter.widget(i) for i in range(splitter.count())]
            total = outer.width() if m.isVisible() else max(360, m.width()-60)
            if splitter == horizontal:
                total -= sum(widths[s] for s in widths if s not in widgets)
            center = max(200,total-sum(widths.get(s,0) for s in widgets))
            for i, widget in enumerate(widgets):
                splitter.setStretchFactor(i,int(widget not in widths))
            splitter.setSizes([widths.get(s,center) for s in widgets])
        if sum(sizes):
            vertical.setSizes(sizes)
        left.setVisible(not hidden)
        m._update_channel_sidebar()
    finally:
        outer.setUpdatesEnabled(True)
    if m.isVisible():
        m._schedule_save()


class TerminalHeader(W.QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.saved = None
        self.grip = TerminalGrip(main)
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.grip)

    def arrange(self, *_):
        m = self.main
        tabs, tools = m.bottom_tabs, m.terminal_tools
        available = tabs.width() - tabs.tabBar().sizeHint().width() - self.grip.sizeHint().width() - 24
        inline = available >= tools.sizeHint().width()
        if inline != (tools.parentWidget() is self):
            layout = self.layout() if inline else m.raw_page.layout()
            layout.insertWidget(0, tools)
        tools.setVisible(m.terminal_pages.currentIndex() == 0 and (not inline or tabs.currentIndex() == m.send_tab))
        self.updateGeometry()

    def collapse(self, index):
        if index < 0:
            return
        tabs = self.main.bottom_tabs
        split = self.main.main_split
        if self.saved is None:
            self.saved = split.sizes(), tabs.minimumHeight(), tabs.maximumHeight()
            tabs.setFixedHeight(tabs.tabBar().sizeHint().height() + 2)
        else:
            sizes, low, high = self.saved
            self.saved = None
            tabs.setMaximumHeight(high)
            tabs.setMinimumHeight(low)
            split.setSizes(sizes)


class SidebarTransition(W.QWidget):
    """Hold the previous composite until Qt has laid out the new splitter."""
    def __init__(self, main, panel, opening):
        super().__init__(main)
        self.setAttribute(C.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.panel = panel
        self.opening = opening
        self.left = panel is main.sidebar
        host = panel.parentWidget()
        # A full-width terminal is outside the upper splitter. When the
        # terminal spans only the workspace, it moves with the main splitter.
        self.content = main.main_split if host is main.top_split else main.center_pages
        self.setGeometry(C.QRect(host.mapTo(main, C.QPoint()), host.size()))
        self.frame = host.grab()
        self.center = C.QRect(self.content.geometry())
        self.bounds = C.QRect(panel.mapTo(self.parentWidget(), C.QPoint()) - self.pos(), panel.size())
        self.progress = 0.
        self.motion = C.QVariantAnimation(self)
        self.motion.setDuration(155)
        self.motion.setStartValue(0.)
        self.motion.setEndValue(1.)
        self.motion.setEasingCurve(C.QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(self.advance)
        self.motion.finished.connect(self.finish)

    def begin(self):
        self.target = C.QRect(self.content.geometry())
        if self.opening:
            self.bounds = C.QRect(self.panel.geometry())
            self.new_panel = self.panel.grab()
        self.show()
        self.raise_()
        C.QTimer.singleShot(0, self.motion, self.motion.start)

    def advance(self, value):
        self.progress = value
        self.update()

    def paintEvent(self, event):
        # A single opaque image per region keeps labels from appearing twice.
        # Source rectangles are in physical pixels, target rectangles in DIPs.
        p = G.QPainter(self)
        old, new = self.center, self.target
        delta = round((new.width() - old.width()) * self.progress)
        target = old.adjusted(-delta if self.left else 0, 0, 0 if self.left else delta, 0)
        ratio = self.frame.devicePixelRatio()
        p.fillRect(self.rect(), self.palette().window())
        p.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(C.QRectF(target), self.frame, C.QRectF(
            old.x() * ratio, old.y() * ratio, old.width() * ratio, old.height() * ratio))
        b = self.bounds
        offset = round(b.width() * (1 - self.progress if self.opening else self.progress))
        dx = -offset if self.left else offset
        p.setClipRect(b.intersected(b.translated(dx, 0)))
        if self.opening:
            p.drawPixmap(b.topLeft() + C.QPoint(dx, 0), self.new_panel)
        else:
            p.drawPixmap(dx, 0, self.frame)
        p.setClipping(False)
        # The other sidebar and its splitter stay anchored throughout.
        if self.left:
            p.setClipRect(self.rect().adjusted(old.right() + 1, 0, 0, 0))
        else:
            p.setClipRect(C.QRect(0, 0, old.left(), self.height()))
        p.drawPixmap(0, 0, self.frame)
        p.end()

    def finish(self):
        self.motion.stop()
        if self.panel._slide_overlay is self:
            self.panel._slide_overlay = None
        self.hide()
        self.deleteLater()
