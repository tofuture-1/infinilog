"""Qt window controls and native Windows drag/resize hit testing."""
import sys
import time

from PySide6 import QtCore, QtGui, QtWidgets
from localization import tr


class Symbol(QtWidgets.QToolButton):
    def __init__(self, kind, label, callback):
        super().__init__()
        self.kind = kind
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setFixedSize(32,30)
        self.setCheckable(kind in ("pin","lock"))
        self.clicked.connect(callback)

    def paintEvent(self,event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.translate(self.rect().center())
        pen = QtGui.QPen(self.palette().buttonText().color(),1.5)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.kind=="lock":
            p.drawRoundedRect(QtCore.QRectF(-6,0,12,8),2,2)
            p.drawArc(QtCore.QRectF(-4 if self.isChecked() else -10,-7,8,10),0,180*16)
            p.drawLine(0,3,0,5)
            p.drawLine(4 if self.isChecked() else -2,-2,4 if self.isChecked() else -2,0)
            if self.isChecked():
                p.drawLine(-4,-2,-4,0)
        elif self.kind=="pin":
            if not self.isChecked():
                p.rotate(35)
            p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                [(-5,-6),(5,-6),(3,-5),(3,0),(6,3),(-6,3),(-3,0),(-3,-5),(-5,-6)]]))
            p.drawLine(0,3,0,8)
        elif self.kind=="min":
            p.drawLine(-6,3,6,3)
        elif self.kind=="max":
            if self.window().isMaximized():
                p.drawRect(-6,-3,9,9)
                p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in [(-3,-4),(-3,-6),(6,-6),(6,3),(4,3)]]))
            else:
                p.drawRect(-5,-5,11,11)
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
                                                 0, 0, 0, 0, 0x0013):
                return
        state = self.windowState()
        self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint,enabled)
        self.setWindowState(state)
        self.show()

    def _install_header(self, central, header):
        self.title_strip = QtWidgets.QWidget()
        self.title_strip.setLayout(header)
        icon = QtWidgets.QLabel()
        icon.setFixedWidth(38)
        icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        icon.setPixmap(self.windowIcon().pixmap(22,22))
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
            if msg.message in (0x84,0xa1,0xa2):
                point = self.mapFromGlobal(QtGui.QCursor.pos())
                x,y = point.x(),point.y()
                if msg.message==0x84 and not self.isMaximized():
                    col = 0 if x<5 else 2 if x>=self.width()-5 else 1
                    row = 0 if y<5 else 2 if y>=self.height()-5 else 1
                    if (col,row)!=(1,1):
                        return True, ((13,12,14),(10,1,11),(16,15,17))[row][col]
                child = self.childAt(point)
                if child is self.maximize_button:
                    if msg.message==0x84:
                        return True,9
                    if msg.message==0xa2:
                        self._maximize_restore()
                    return True,0
                if msg.message==0x84 and child is self.title_strip:
                    return True,2
        return super().nativeEvent(event_type,message)
