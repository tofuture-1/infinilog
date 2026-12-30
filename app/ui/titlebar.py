"""Qt window controls and native Windows drag/resize hit testing."""
import sys
import time

from PySide6 import QtCore, QtGui, QtWidgets
from app.ui.localization import tr


class TrackedTabs(QtWidgets.QTabBar):
    """Use one full-height hover target for painting and child buttons."""
    def __init__(self):
        super().__init__()
        self.hover_index = -1
        self.setMouseTracking(True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover)
        self.setDrawBase(False)
        self.recheck = QtCore.QTimer(self)
        self.recheck.setSingleShot(True)
        self.recheck.timeout.connect(self.refresh_hover)

        self.motion = QtCore.QVariantAnimation(self)
        self.motion.setDuration(160)
        self.motion.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(lambda _: self.update())
        self.previous = -1
        self.currentChanged.connect(self.animate_selection)

    def animate_selection(self, index):
        if self.objectName() == "modeTabs":
            return
        prior = self.previous
        self.previous = index
        start = self.indicator_rect(prior)
        self.motion.stop()
        end = self.tabRect(index)
        if self.isVisible() and start.isValid() and end.isValid() and start != end:
            self.motion.setStartValue(start)
            self.motion.setEndValue(end)
            self.motion.start()
        self.update()

    def indicator_rect(self, index):
        if self.motion.state() == self.motion.State.Running:
            return self.motion.currentValue()
        return self.tabRect(index) if index >= 0 else QtCore.QRect()

    def paint_indicator(self, painter, accent):
        if self.currentIndex() < 0 or self.objectName() == "modeTabs":
            return
        rect = self.indicator_rect(self.currentIndex())
        painter.fillRect(rect.left()+8, self.height()-3, max(0, rect.width()-16), 2, accent)

    def reveal(self, index):
        if index != self.hover_index:
            self.hover_index = index
            # Native QTabBar invalidates only the shorter native tab rect.
            self.update()

    def track(self, point):
        index = -1
        if self.rect().contains(point):
            for i in range(self.count()):
                rect = self.tabRect(i)
                if self.isTabVisible(i) and rect.left() <= point.x() <= rect.right():
                    index = i
                    break
        if self.hover_index != index:
            self.reveal(index)

    def event(self, event):
        kind = event.type()
        types = QtCore.QEvent.Type
        result = super().event(event)
        if kind in (types.HoverMove, types.HoverEnter, types.MouseMove, types.Enter):
            self.track(event.position().toPoint())
        elif kind in (types.Show, types.Move, types.Resize, types.WindowActivate) and hasattr(self, "recheck"):
            self.recheck.start(0)
        elif kind in (types.HoverLeave, types.Leave, types.Hide, types.WindowDeactivate):
            self.reveal(-1)
        return result

    def refresh_hover(self):
        self.reveal(-1)
        if self.isVisible():
            cursor = QtGui.QCursor.pos()
            target = QtWidgets.QApplication.widgetAt(cursor)
            if target is self or (target is not None and self.isAncestorOf(target)):
                self.track(self.mapFromGlobal(cursor))

    def paint_hover(self, painter, accent):
        index = self.hover_index
        if not (0 <= index < self.count() and self.isTabVisible(index)):
            return
        if self.objectName() == "modeTabs" and index == self.currentIndex():
            return
        rect = self.tabRect(index)
        tint = QtGui.QColor(accent)
        tint.setAlpha(52)
        painter.save()
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(QtCore.QRectF(rect.x()+2, 2, rect.width()-4, self.height()-4), 5, 5)
        painter.restore()


class TabClose(QtWidgets.QToolButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.fade = QtCore.QVariantAnimation(self)
        self.fade.setDuration(105)
        self.fade.setStartValue(0.)
        self.fade.setEndValue(1.)
        self.fade.valueChanged.connect(lambda _: parent.update(self.geometry()))

    def enterEvent(self, event):
        super().enterEvent(event)
        self.fade.setDirection(QtCore.QAbstractAnimation.Direction.Forward)
        self.fade.start()

    def leaveEvent(self, event):
        self.fade.setDirection(QtCore.QAbstractAnimation.Direction.Backward)
        self.fade.start()
        super().leaveEvent(event)

    def paintEvent(self, event):
        # The parent paints both the hover surface and glyph in the same frame.
        # This child retains native hit testing and keyboard accessibility.
        pass

    def draw_glyph(self, painter, rect, ink):
        painter.save()
        level = (self.fade.currentValue() or 0.) if self.isEnabled() else 0.
        if level:
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(208, 47, 63, int(255*level)))
            painter.drawRoundedRect(rect.adjusted(1,1,-1,-1), 5, 5)
        if not self.isEnabled():
            painter.setOpacity(.52)
        painter.setPen(QtGui.QPen(QtGui.QColor("white" if level > .5 else ink), 1.6))
        painter.translate(rect.center())
        painter.drawLine(-4,-4,4,4)
        painter.drawLine(-4,4,4,-4)
        painter.restore()


class ModeTabs(TrackedTabs):
    """Keep the native tab hit boxes and slide only the connected surface."""
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Expanding)
        self.status_colors = {}
        self.position = 0.
        self.slide = QtCore.QVariantAnimation(self)
        self.slide.setDuration(160)
        self.slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.slide.valueChanged.connect(self._move_surface)
        self.currentChanged.connect(self._select)

    def _move_surface(self, value):
        self.position = float(value)
        self.update()

    def _select(self, index):
        self.slide.stop()
        if self.objectName() != "modeTabs":
            self.update()
            return
        if not self.isVisible() or not self.style().styleHint(QtWidgets.QStyle.StyleHint.SH_Widget_Animate):
            self._move_surface(index)
            return
        self.slide.setStartValue(self.position)
        self.slide.setEndValue(float(index))
        self.slide.start()

    def paintEvent(self, event):
        if not self.count():
            return super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        accent = QtGui.QColor(self.property("accent") or "#779FDF")
        surface = QtGui.QColor(self.property("surface") or "#111925")
        ink = QtGui.QColor(self.property("ink") or "#c5cee0")
        a, b = self.tabRect(0), self.tabRect(self.count() - 1)
        # QTabBar's native tab rect can be shorter than its title-strip slot.
        # Use the full widget height for clipping, hover and selection alike.
        def bounds(index):
            rect = self.tabRect(index)
            rect.setTop(0)
            rect.setBottom(self.height()-1)
            return rect

        left = a.x() + (b.x()-a.x()) * self.position
        width = a.width() + (b.width()-a.width()) * self.position
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        if self.objectName() == "modeTabs":
            p.setBrush(surface)
            p.drawRoundedRect(QtCore.QRectF(2, 4, b.right()-3, self.height()-8), 8, 8)
            # State belongs to one tab only. Clip the animated selection to each
            # tab so switching workbenches cannot recolor its neighbour.
            selection = QtCore.QRectF(left+3, 5, width-6, self.height()-10)
            for index in range(self.count()):
                rect = bounds(index)
                p.save()
                p.setClipRect(rect)
                if index in self.status_colors:
                    p.setBrush(QtGui.QColor(self.property("activeSurface") or "#191725"))
                    p.drawRoundedRect(QtCore.QRectF(rect.x()+3, 5, rect.width()-6, self.height()-10), 7, 7)
                    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                    p.setPen(QtGui.QPen(accent, 1.2))
                else:
                    p.setBrush(accent)
                p.drawRoundedRect(selection, 7, 7)
                p.restore()
        self.paint_hover(p, accent)
        self.paint_indicator(p, accent)
        font = p.font()
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        p.setFont(font)
        for i in range(self.count()):
            label = self.tabRect(i)
            label.setTop(0)
            label.setBottom(self.height()-1)
            if self.objectName() == "modeTabs":
                active_ink = "#101c30" if accent.lightness() > 145 else "#ffffff"
                p.setPen(QtGui.QColor(active_ink) if abs(self.position-i)<.5 else ink)
            else:
                p.setPen(accent if i == self.currentIndex() else ink)
            if i in self.status_colors:
                color = QtGui.QColor(self.status_colors[i])
                if ink.lightness() < 128:
                    color = QtGui.QColor({"#70afff": "#005ebd", "#31dbac": "#006c50",
                                          "#e6ac47": "#874700", "#c59afa": "#6c2c9e"}.get(color.name(), color.name()))
                p.setPen(color)
            p.drawText(label, QtCore.Qt.AlignmentFlag.AlignCenter, self.tabText(i))
        p.end()


class AppIcon(QtWidgets.QAbstractButton):
    """One fixed hit target; only the artwork animates."""
    def __init__(self):
        super().__init__()
        self.setFixedWidth(38)
        self.setMinimumHeight(32)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.state, self.bright = "off", False
        self.can_state = None
        self.pulse = QtCore.QVariantAnimation(self)
        self.pulse.setDuration(2400)
        self.pulse.setLoopCount(-1)
        self.pulse.setStartValue(65.)
        self.pulse.setKeyValueAt(.5, 150.)
        self.pulse.setEndValue(65.)
        self.pulse.setEasingCurve(QtCore.QEasingCurve.Type.InOutSine)
        self.pulse.valueChanged.connect(lambda _: self.update())
        self.hover = QtCore.QVariantAnimation(self)
        self.hover.setStartValue(0.)
        self.hover.setEndValue(1.)
        self.hover.setDuration(140)
        self.hover.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.hover.valueChanged.connect(lambda _: self.update())

    def enterEvent(self, event):
        self.hover.setDirection(QtCore.QAbstractAnimation.Direction.Forward)
        self.hover.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.setDirection(QtCore.QAbstractAnimation.Direction.Backward)
        self.hover.start()
        super().leaveEvent(event)

    COLORS = {"off": "#8996a9", "opening": "#e6ac47", "waiting": "#70afff",
              "receiving": "#31dbac", "demo": "#c59afa"}

    def show_state(self, state, bright, label, action, can_state="off", can_active=False, mounted=False):
        second = can_state if mounted else None
        if (state, second) != (self.state, self.can_state):
            self.state, self.can_state = state, second
            if state != "off" or second not in (None, "off"):
                if self.pulse.state() != self.pulse.State.Running:
                    self.pulse.start()
            else:
                self.pulse.stop()
            self.update()
        tabs = self.window().workbench_tabs
        colors = {i: self.COLORS[x] for i, x in enumerate((state, second)) if x and x != "off"}
        if tabs.status_colors != colors:
            tabs.status_colors = colors
            tabs.update()
        hint = tr("串口", "Serial") + f" · {label}"
        if tabs.tabToolTip(0) != hint:
            tabs.setTabToolTip(0, hint)
        if mounted:
            status = {"off": tr("未连接"), "waiting": tr("等待数据", "Waiting"),
                      "receiving": tr("正在接收", "Receiving")}[can_state]
            if tabs.count() > 1 and tabs.tabToolTip(1) != status:
                tabs.setTabToolTip(1, status)
            hint += f"\nCAN · {status}"
        hint += "\n" + (self.window().can_panel.toggle.text() if can_active else action)
        if self.toolTip() != hint:
            self.setToolTip(hint)
            self.setAccessibleName(hint)

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        size = 24 + 4 * round(self.hover.currentValue() or 0., 2)
        size = int(size) - (2 if self.isDown() else 0)
        cx, cy = self.width() // 2, self.height() // 2
        states = [s for s in (self.state, self.can_state) if s and s != "off"]
        if states:
            alpha = int(self.pulse.currentValue() or 65)
            glow = QtGui.QRadialGradient(cx, cy, 20)
            for t, state in ((0., states[0]), (.58, states[0]), (.78, states[-1])):
                color = QtGui.QColor(self.COLORS[state])
                if len(states) == 2 and t > .7 and states[0] == states[1]:
                    color = QtGui.QColor("#a286ff")
                color.setAlpha(alpha)
                glow.setColorAt(t, color)
            glow.setColorAt(1., QtCore.Qt.GlobalColor.transparent)
            p.fillRect(self.rect(), glow)
        rect = QtCore.QRect(cx-size//2, cy-size//2, size, size)
        mask = QtGui.QPainterPath()
        mask.addRoundedRect(QtCore.QRectF(rect), size * .23, size * .23)
        p.setClipPath(mask)
        self.window().windowIcon().paint(p, rect)
        p.end()


class Symbol(QtWidgets.QToolButton):
    def __init__(self, kind, label, callback):
        super().__init__()
        self.kind = kind
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setFixedSize(32 if kind=="lock" else 38, 30)
        if kind != "lock":
            self.setObjectName("captionControl")
        self.setCheckable(kind in ("pin","lock"))
        if callback is not None:
            self.clicked.connect(callback)

    def paintEvent(self,event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.translate(self.width()/2, self.height()/2)
        pen = QtGui.QPen(self.palette().buttonText().color(),1.5)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.kind in ("undo", "redo"):
            # Align the shaft with physical pixels even at fractional Windows DPI.
            dpr = self.devicePixelRatioF()
            if not self.isEnabled():
                p.setOpacity(.62)
            stroke = max(2, round(2.25 * dpr))
            pen.setWidthF(stroke / dpr)
            pen.setJoinStyle(QtCore.Qt.PenJoinStyle.MiterJoin)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.SquareCap)
            p.setPen(pen)
            center = self.height() * dpr / 2
            offset = round(center - stroke / 2) + stroke / 2 - center
            p.translate(0, offset / dpr)
            if self.kind == "redo":
                p.scale(-1, 1)
            point = QtCore.QPointF
            p.drawLine(point(-8, 0), point(9, 0))
            p.drawPolyline(QtGui.QPolygonF([point(-2, -7), point(-9, 0), point(-2, 7)]))
        elif self.kind == "add":
            pen.setColor(QtGui.QColor(self.property("ink") or "#c5cee0"))
            pen.setWidthF(1.6)
            p.setPen(pen)
            p.drawLine(-5, 0, 5, 0)
            p.drawLine(0, -5, 0, 5)
        elif self.kind=="lock":
            p.drawRoundedRect(QtCore.QRectF(-6,-1,12,9),2,2)
            shackle = QtGui.QPainterPath(QtCore.QPointF(4,-1))
            shackle.lineTo(4,-4)
            shackle.cubicTo(4,-9,-4,-9,-4,-4)
            if self.isChecked():
                shackle.lineTo(-4,-1)
            p.drawPath(shackle)
            p.drawLine(0,2,0,5)
        elif self.kind == "pages":
            p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(-5,-2), QtCore.QPoint(0,3), QtCore.QPoint(5,-2)]))
        elif self.kind == "tools":
            for y, x in ((-5, -3), (0, 3), (5, -1)):
                p.drawLine(-7, y, x-2, y)
                p.drawLine(x+2, y, 7, y)
                p.drawEllipse(QtCore.QPointF(x, y), 1.8, 1.8)
        elif self.kind=="pin":
            if not self.isChecked():
                p.rotate(35)
            p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                [(-5,-6),(5,-6),(3,-5),(3,0),(6,3),(-6,3),(-3,0),(-3,-5),(-5,-6)]]))
            p.drawLine(0,3,0,8)
        elif self.kind=="min":
            p.drawLine(-6,0,6,0)
        elif self.kind=="max":
            if self.window().isMaximized():
                p.drawRect(-6,-3,9,9)
                p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in [(-3,-4),(-3,-6),(6,-6),(6,3),(4,3)]]))
            else:
                p.drawRect(-5,-5,10,10)
        else:
            p.drawLine(-5,-5,5,5)
            p.drawLine(-5,5,5,-5)
        p.end()


class SidebarToggle(QtWidgets.QToolButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.translate(self.width()/2, self.height()/2)
        if self.property("leftSide"):
            p.scale(-1, 1)
        color = QtGui.QColor(self.property("accent") or "#779FDF")
        p.setPen(QtGui.QPen(color, 1.6))
        p.drawRoundedRect(QtCore.QRectF(-9,-7,18,14), 2, 2)
        p.drawLine(3,-7,3,7)
        if self.isChecked():
            p.fillRect(4,-6,4,12,color)
        p.end()


class PageTabs(TrackedTabs):
    """Reserve space for the close affordance without shifting tab labels."""
    def __init__(self):
        super().__init__()
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setMovable(True)
        self.setUsesScrollButtons(False)
        self.setElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.setObjectName("workspaceHeaderTabs")
        self.setStyleSheet("QTabBar::tab { padding: 0 4px 2px; margin:0; border:0; background:transparent; }")

    def tabSizeHint(self, index):
        fm = self.fontMetrics()
        text_width = max(fm.horizontalAdvance(tr("波形工作区 1", "Workspace 1")),
                         fm.horizontalAdvance(self.tabText(index)))
        padding = 60
        return QtCore.QSize(max(fm.horizontalAdvance("M")*8, text_width+padding),
                            max(32, fm.height()+12))

    def fit_pages(self, available):
        # Show complete adjacent tabs around the selection. All pages remain
        # accessible through the page list, including on very narrow screens.
        current = self.currentIndex()
        if current < 0:
            return 0
        # Budget using the actual font, padding and close-button geometry.
        widths = [self.tabSizeHint(i).width() for i in range(self.count())]
        start = end = current
        width = widths[current]
        while start > 0 and width + widths[start-1] <= available:
            start -= 1
            width += widths[start]
        while end + 1 < self.count() and width + widths[end+1] <= available:
            end += 1
            width += widths[end]
        with QtCore.QSignalBlocker(self):
            self.setTabVisible(current, True)
            for i in range(self.count()):
                self.setTabVisible(i, start <= i <= end)
        return min(available, width)

    def reveal(self, index):
        super().reveal(index)
        for i in range(self.count()):
            button = self.tabButton(i, self.ButtonPosition.RightSide)
            if button is not None:
                active = i == index and self.count() > 1
                if active and button.isHidden():
                    button.show()
                button.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                                    not active or not button.isEnabled())

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        accent = QtGui.QColor(self.property("accent") or "#779FDF")
        self.paint_hover(painter, accent)
        for i in range(self.count()):
            if not self.isTabVisible(i):
                continue
            rect = self.tabRect(i)
            rect.setHeight(self.height())
            painter.setPen(accent if i == self.currentIndex() else QtGui.QColor(self.property("ink") or "#c5cee0"))
            close = self.tabButton(i, self.ButtonPosition.RightSide)
            margin = 29 if close and close.isVisible() else 8
            label = rect.adjusted(margin,0,-margin,0)
            text = self.fontMetrics().elidedText(self.tabText(i), self.elideMode(), max(0,label.width()))
            painter.drawText(label, QtCore.Qt.AlignCenter, text)
            if i == self.hover_index and self.count() > 1 and isinstance(close, TabClose):
                box = QtCore.QRectF(close.geometry())
                if not rect.contains(close.geometry()):
                    box.moveCenter(QtCore.QPointF(rect.right()-15, rect.height()/2))
                box.moveCenter(QtCore.QPointF(box.center().x(), self.height()/2))
                close.draw_glyph(painter, box, self.property("ink") or "#c5cee0")
        self.paint_indicator(painter, accent)
        painter.end()


class WorkspaceStrip(QtWidgets.QWidget):
    """Keep tabs and actions at opposite edges of the visible chart area."""
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.can_tabs = PageTabs()
        self.can_tabs.setMovable(False)
        self.can_tabs.currentChanged.connect(self.select_can)
        self.setObjectName("workspaceStrip")
        self.setMinimumHeight(34)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        self.setMaximumHeight(42)
        for child in (main.header_tabs, main.ws_add_btn, main.workspace_corner, self.can_tabs):
            child.setParent(self)
            child.show()
        main.center_pages.installEventFilter(self)

    def select_can(self, index):
        if index >= 0:
            self.main.can_panel.pages.setCurrentIndex(self.can_tabs.tabData(index))

    def sync_can(self, *_):
        panel = self.main.can_panel
        pages, bar = panel.pages, self.can_tabs
        current = pages.currentIndex()
        groups = [
            (tr("报文监视", "Frames"), [0]),
            (tr("总线统计", "Statistics"), [2, 1]),
            (tr("数据解析", "Data views"), list(range(3, pages.count()))),
        ]
        if not hasattr(self, "recent_pages"):
            self.recent_pages = {}
        with QtCore.QSignalBlocker(bar):
            while bar.count():
                bar.removeTab(0)
            for group, (name, indices) in enumerate(groups):
                members = [i for i in indices if i < pages.count() and pages.isTabVisible(i)]
                if not members:
                    continue
                if current in members:
                    self.recent_pages[group] = pages.widget(current)
                    panel.set_subpages(members)
                recent = self.recent_pages.get(group)
                selected = next((i for i in members if pages.widget(i) is recent), members[0])
                tab = bar.addTab(name)
                bar.setTabData(tab, selected)
                bar.setTabToolTip(tab, " / ".join(pages.tabText(i).split("  ")[0] for i in members))
                if current in members:
                    bar.setCurrentIndex(tab)
        if bar.previous != bar.currentIndex():
            bar.animate_selection(bar.currentIndex())
        self.arrange()
        bar.refresh_hover()

    def eventFilter(self, obj, event):
        if event.type() in (QtCore.QEvent.Type.Move, QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.Show):
            self.main._align_header()
            self.arrange()
        return False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        m = self.main
        if not self.isVisible():
            return
        log = m.workbench_tabs.currentIndex() == 0
        bar = m.header_tabs if log else self.can_tabs
        add, actions = m.ws_add_btn, m.workspace_corner
        m.header_tabs.setVisible(log)
        self.can_tabs.setVisible(not log)
        m.lock_btn.setVisible(log)
        add.setVisible(log)
        center = m.center_pages
        origin = self.mapTo(m, QtCore.QPoint()).x()
        start = center.mapTo(m, QtCore.QPoint()).x() - origin
        end = start + center.width()
        m.tools_btn.setVisible(log)
        actions.layout().invalidate()
        controls = 3 + (5 if log else 3) * 31 - 1
        # Borrow empty title space before eliding the active page on small screens.
        add_width = add.width() if log else 0
        active = bar.currentIndex()
        page_width = bar.tabSizeHint(active).width() if active >= 0 else 0
        minimum = controls + add_width + 10 + page_width
        right = min(self.width(), max(minimum, end)) if m.right_sidebar.isVisible() else self.width()
        left = max(0, min(start, right - minimum))
        actions.setGeometry(right-controls, 0, controls, self.height())
        actions.layout().activate()
        available = max(0, right-controls-left-add_width-10)
        width = bar.fit_pages(available)
        bar.setGeometry(left, 0, width, self.height())
        add.setFixedHeight(self.height())
        add.move(left+width+2, 0)


class TitleStrip(QtWidgets.QWidget):
    """Receive client-area presses even in a maximized frameless window."""
    origin = None

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.origin = event.globalPosition().toPoint()
            self.grabMouse()
            self.offset = self.origin - self.window().frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.origin is None or not event.buttons() & QtCore.Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        pos = event.globalPosition().toPoint()
        if (pos-self.origin).manhattanLength() < QtWidgets.QApplication.startDragDistance():
            return
        win = self.window()
        if win.isMaximized():
            ratio = self.offset.x() / max(1, win.width())
            area = win.screen().availableGeometry()
            restore = win.normalGeometry().size()
            win.showNormal()
            if not restore.isValid() or restore.width() >= .96 * area.width() or restore.height() >= .96 * area.height():
                win.resize(round(area.width() * .82), round(area.height() * .8))
            self.offset.setX(round(win.width() * ratio))
        win.move(pos - self.offset)

    def mouseReleaseEvent(self, event):
        self.releaseMouse()
        self.origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.releaseMouse()
        self.origin = None
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.window()._maximize_restore()
        else:
            super().mouseDoubleClickEvent(event)


class WindowChrome:
    def _maximize_restore(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def _pin(self, enabled):
        if sys.platform == "win32" and QtGui.QGuiApplication.platformName() == "windows":
            import ctypes
            # Change Z-order without hiding, activating or recreating the Qt window.
            ptr = ctypes.c_void_p
            if ctypes.windll.user32.SetWindowPos(ptr(int(self.winId())), ptr(-1 if enabled else -2),
                                                 0, 0, 0, 0, 0x0213):
                return
        state = self.windowState()
        self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint,enabled)
        self.setWindowState(state)
        self.show()

    def _install_header(self, central, header):
        self.title_strip = TitleStrip()
        self.title_strip.setObjectName("titleStrip")
        self.title_strip.setLayout(header)
        self.workbench_tabs.setDrawBase(False)
        self.workbench_tabs.setExpanding(False)
        self.fps_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.fps_label.setMinimumWidth(55)
        self.fps_label.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.update_btn.setObjectName("versionButton")
        self.channel_panel_btn.setObjectName("channelsButton")
        icon = self.quick_connect = AppIcon()
        def quick_action():
            if self.workbench_tabs.currentIndex() == 1:
                self.can_panel.toggle.click()
            elif self.is_demo:
                self.demo_btn.click()
            else:
                self.connect_btn.click()
        icon.clicked.connect(quick_action)
        icon.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        icon.customContextMenuRequested.connect(self._connection_menu)
        header.insertWidget(0,icon)
        self.pin_button = Symbol("pin", tr("置顶", "Always on top"), self._pin)
        header.addWidget(self.pin_button)
        if self.integrated:
            header.addWidget(Symbol("min",tr("最小化","Minimize"),self.showMinimized))
            self.maximize_button = Symbol("max",tr("最大化或还原","Maximize or restore"),self._maximize_restore)
            header.addWidget(self.maximize_button)
            header.addWidget(Symbol("close",tr("关闭","Close"),self.close))
        wrapper = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(wrapper)
        column.setSpacing(0)
        column.setContentsMargins(0,0,0,0)
        column.addWidget(self.title_strip)
        column.addWidget(central,1)
        self.setCentralWidget(wrapper)
        self._paint_count = 0
        self._fps_epoch = time.monotonic()
        self._paint_pending = False
        self.center_pages.installEventFilter(self)
        self.fps_timer = QtCore.QTimer(self)
        self.fps_timer.timeout.connect(self._display_fps)
        self.fps_timer.start(1000)

    def _paint_done(self):
        self._paint_pending = False
        self._paint_count += 1

    def _display_fps(self):
        now = time.monotonic()
        fps = self._paint_count / max(.01,now-self._fps_epoch)
        self.fps_label.setText("—" if self.isMinimized() or not self.isVisible() else f"{fps:.0f} FPS")
        self.fps_label.setToolTip(tr("最近 1 秒 · 绘图","Last second · Draw") + f" {sum(self.draw_ms)/max(1,len(self.draw_ms)):.1f} ms")
        self._fps_epoch = now
        self._paint_count = 0

    def _connection_menu(self, _):
        menu = QtWidgets.QMenu(self)
        serial = self.demo_btn if self.is_demo else self.connect_btn
        can = self.can_panel
        for title, button in ((tr("串口", "Serial"), serial), ("CAN", can.toggle)):
            if button is can.toggle and not can.mounted:
                continue
            entry = menu.addAction(title + " · " + button.text(), button.click)
            entry.setEnabled(button.isEnabled())
        menu.addSeparator()
        if can.mounted:
            for connect, caption in ((True, tr("全部连接", "Connect both")),
                                     (False, tr("全部断开", "Disconnect both"))):
                targets = []
                if (self.worker is None) == connect:
                    targets.append(serial)
                if (can.operation != "capture") == connect:
                    targets.append(can.toggle)
                action = menu.addAction(caption)
                ready = not connect or (not self.is_demo and can.devices.currentData() is not None)
                action.setEnabled(bool(targets) and ready and all(b.isEnabled() for b in targets))
                def run(_, buttons=tuple(targets), opening=connect):
                    for button in buttons:
                        active = can.operation == "capture" if button is can.toggle else self.worker is not None
                        if active != opening:
                            button.click()
                action.triggered.connect(run)
        menu.addAction(tr("连接设置", "Connection settings"), self.connection_btn.click)
        menu.addAction(tr("窗口菜单", "Window menu"), self._system_menu)
        menu.exec(self.quick_connect.mapToGlobal(self.quick_connect.rect().bottomLeft()))
        menu.deleteLater()

    def _system_menu(self):
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes
        user = ctypes.windll.user32
        hwnd = wintypes.HWND(int(self.winId()))
        user.GetSystemMenu.restype = wintypes.HMENU
        menu = wintypes.HMENU(user.GetSystemMenu(hwnd, False))
        pos = wintypes.POINT()
        user.GetCursorPos(ctypes.byref(pos))
        command = user.TrackPopupMenu(menu, 0x102, pos.x, pos.y, 0, hwnd, None)
        if command:
            user.PostMessageW(hwnd, 0x112, command, 0)

    def nativeEvent(self, event_type, message):
        if sys.platform=="win32" and getattr(self,"integrated",False) and hasattr(self,"maximize_button"):
            import ctypes
            from ctypes.wintypes import MSG
            msg = MSG.from_address(int(message))
            if msg.message == 0xa5 and msg.wParam == 2:
                self._system_menu()
                return True,0
            if msg.message == 0xa3 and msg.wParam == 2:  # WM_NCLBUTTONDBLCLK on HTCAPTION
                self._maximize_restore()
                return True, 0
            if msg.message == 0x84:  # WM_NCHITTEST
                point = self.mapFromGlobal(QtGui.QCursor.pos())
                hit = self._title_hit(point)
                if hit is not None:
                    return True, 1 if hit == 2 else hit
        return super().nativeEvent(event_type,message)

    def _title_hit(self, point):
        child = self.childAt(point)
        # Client buttons need both Qt press and release events, including at the top edge.
        if isinstance(child, QtWidgets.QAbstractButton) and self.title_strip.isAncestorOf(child):
            return 1  # HTCLIENT
        x, y = point.x(), point.y()
        if not self.isMaximized():
            col = 0 if x < 5 else 2 if x >= self.width()-5 else 1
            row = 0 if y < 5 else 2 if y >= self.height()-5 else 1
            if (col, row) != (1, 1):
                return ((13, 12, 14), (10, 1, 11), (16, 15, 17))[row][col]
        if child is self.title_strip:
            return 2
        if child and self.title_strip.isAncestorOf(child):
            if isinstance(child, QtWidgets.QTabBar):
                if child.tabAt(child.mapFrom(self,point)) >= 0:
                    return 1
            return 2
        return None
