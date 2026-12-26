"""Qt window controls and native Windows drag/resize hit testing."""
import sys
import time

from PySide6 import QtCore, QtGui, QtWidgets
from app.ui.localization import tr


class ModeTabs(QtWidgets.QTabBar):
    """Keep the native tab hit boxes and slide only the connected surface."""
    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Expanding)
        self.position = 0.
        self.slide = QtCore.QVariantAnimation(self)
        self.slide.setDuration(155)
        self.slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.slide.valueChanged.connect(self._move_surface)
        self.currentChanged.connect(self._select)

    def _move_surface(self, value):
        self.position = float(value)
        self.update()

    def _select(self, index):
        self.slide.stop()
        if not self.isVisible() or not self.style().styleHint(QtWidgets.QStyle.StyleHint.SH_Widget_Animate):
            self._move_surface(index)
            return
        self.slide.setStartValue(self.position)
        self.slide.setEndValue(float(index))
        self.slide.start()

    def paintEvent(self, event):
        if self.count() != 2:
            return super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        accent = QtGui.QColor(self.property("accent") or "#779FDF")
        surface = QtGui.QColor(self.property("surface") or "#111925")
        ink = QtGui.QColor(self.property("ink") or "#c5cee0")
        a, b = self.tabRect(0), self.tabRect(1)
        left = a.x() + (b.x()-a.x()) * self.position
        width = a.width() + (b.width()-a.width()) * self.position
        rect = QtCore.QRectF(left, 4, width, self.height()+7)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(surface)
        p.drawRoundedRect(rect, 8, 8)
        p.setBrush(accent)
        p.drawRoundedRect(QtCore.QRectF(left+10, 4, width-20, 2), 1, 1)
        hover = self.tabAt(self.mapFromGlobal(QtGui.QCursor.pos())) if self.underMouse() else -1
        font = p.font()
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        p.setFont(font)
        for i in range(2):
            label = self.tabRect(i)
            label.setTop(0)
            label.setBottom(self.height()-1)
            p.setPen(accent if i in (self.currentIndex(), hover) else ink)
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

    def show_state(self, state, bright, label, action):
        if (state, bright) != (self.state, self.bright):
            self.state, self.bright = state, bright
            self.update()
        hint = tr("串口","Serial") + f" · {label} · {action}"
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
        color = QtGui.QColor({"off":"#8996a9", "opening":"#e6ac47",
                              "waiting":"#70afff", "receiving":"#31dbac"}[self.state])
        if self.state != "off" or self.hasFocus() or self.underMouse():
            glow = QtGui.QRadialGradient(cx, cy, 19)
            glow.setColorAt(.53, QtGui.QColor(color.red(),color.green(),color.blue(),180 if self.bright else 90))
            glow.setColorAt(1, QtCore.Qt.GlobalColor.transparent)
            p.fillRect(self.rect(), glow)
        self.window().windowIcon().paint(p, cx-size//2, cy-size//2, size, size)
        p.translate(cx+10, cy+7)
        p.setPen(QtGui.QPen(QtGui.QColor("#0c1724"),1.3))
        p.setBrush(color.lighter(125) if self.bright else color)
        p.drawEllipse(QtCore.QPointF(),6,6)
        pen = QtGui.QPen(QtGui.QColor("#0c1724"),1.45)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.state == "off":
            p.drawLine(-2,0,2,0)
        elif self.state == "opening":
            p.drawArc(QtCore.QRectF(-3,-3,6,6), (45 if self.bright else 225)*16, 220*16)
        elif self.state == "waiting":
            p.drawEllipse(QtCore.QPointF(),2.6,2.6)
        else:
            for x, h in ((-2,1),(0,3 if self.bright else 2),(2,2 if self.bright else 1)):
                p.drawLine(x,-h,x,h)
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
        self.clicked.connect(callback)

    def paintEvent(self,event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.translate(self.width()/2, self.height()/2)
        pen = QtGui.QPen(self.palette().buttonText().color(),1.5)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.kind=="lock":
            p.drawRoundedRect(QtCore.QRectF(-6,-1,12,9),2,2)
            shackle = QtGui.QPainterPath(QtCore.QPointF(4,-1))
            shackle.lineTo(4,-4)
            shackle.cubicTo(4,-9,-4,-9,-4,-4)
            if self.isChecked():
                shackle.lineTo(-4,-1)
            p.drawPath(shackle)
            p.drawLine(0,2,0,5)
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
        self.title_strip = QtWidgets.QWidget()
        self.title_strip.setObjectName("titleStrip")
        self.title_strip.setLayout(header)
        self.workbench_tabs.setDrawBase(False)
        self.workbench_tabs.setExpanding(False)
        self.fps_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.fps_label.setMinimumWidth(65)
        self.fps_label.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.update_btn.setObjectName("versionButton")
        self.channel_panel_btn.setObjectName("channelsButton")
        icon = self.quick_connect = AppIcon()
        icon.clicked.connect(lambda: self.demo_btn.click() if self.is_demo else self.connect_btn.click())
        icon.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        icon.customContextMenuRequested.connect(lambda _: self._system_menu())
        header.insertWidget(0,icon)
        header.addWidget(Symbol("pin",tr("置顶","Always on top"),self._pin))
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
                    return True, hit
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
        return 2 if child is self.title_strip else None
