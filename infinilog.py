#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
INFINILOG — 高性能串口示波器 / 串口助手（PySide6 + pyqtgraph）

功能：
  * JustFloat / FireWater / RawData 三种协议
  * 多通道实时波形，通道数据面板在右侧（类似 VOFA+）
  * 多个波形窗口（2×2 网格），每个窗口独立选择通道、独立缩放/拖动
  * 通道临时重命名、显示/隐藏，配置自动保存到 infinilog_config.json
  * 原始数据 HEX / ASCII 查看，文本 / HEX 发送
  * 9600 ~ 2 Mbps 常用波特率，数据位/校验/停止位/流控可配
  * 内置演示数据，不接硬件也能看效果

运行：
  python infinilog.py
  python infinilog.py --demo
  python infinilog.py --demo --screenshot shot.png
"""
from __future__ import annotations

import argparse
import faulthandler
import zipfile
from heapq import merge
import csv
import json
import math
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Optional

# ----------------------------------------------------------------------------
# 本地依赖目录（pip install --target .deps ...）
# ----------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
_FROZEN = bool(getattr(sys, "frozen", False))
if _FROZEN:
    _HERE = os.path.dirname(os.path.abspath(sys.executable))
_DEPS = os.path.join(_HERE, ".deps")
if not _FROZEN and os.path.isdir(_DEPS):
    sys.path.insert(0, _DEPS)

try:
    import numpy as np
    import serial
    from serial.tools import list_ports
    import pyqtgraph as pg
    from PySide6 import QtCore, QtGui, QtWidgets
    from app.ui.chart_options import DisplayTimer, RefreshChoice, MarkClick, chart_font, rate as display_rate
    from app.ui.workspace_widgets import (
        ActivityButton, ChannelNameEdit, ConnectionLamp, FocusWheelGuard, FrostedCard,
        TimeRangeSlider, WorkbenchSurface,
    )
    from app.core.acquisition import (
        JF_TAIL, MAX_CHANNELS, CAPACITY, RAW_DISPLAY_BYTES, ParserBase, JustFloatParser,
        FireWaterParser, RawParser, make_parser, ChannelBuffer, BaseSource, SerialWorker, DemoWorker,
    )
    from app.core.recording import CsvExport, recover_recordings
    from app.ui import scope_tools
    from app.core.scope_sources import ScopeSources
    from app.core.plot_sampling import display_samples, peak_samples, engine_name
    from app.ui.csv_replay import ReplayDialog
    from app.ui.localization import tr, set_language, is_english
    from app.ui.serial_commands import CommandPresets, LINE_ENDINGS, encode_payload, validate_presets
    from app.ai.serial_read_api import CommandGrant, SampleReadServer
    from app.ui.decimal_axis import DecimalAxis, ScopeAxis, decimal_text
    from app.plugins.can_workbench import CanWorkbench
    from app.core.config_migration import SCHEMA_VERSION, read_settings, write_settings
    import app.ui.card_layout as tree
    from app.ui.workspace_widgets import CardAction, CardHeader, plot_action_icon
    from app.ui.components import Component, library, validate_options, KINDS
    from app.ui.workspace_layout import LayoutMixin
    from app.ui.titlebar import WindowChrome, Symbol, ModeTabs, PageTabs, TabClose, WorkspaceStrip, SidebarToggle
    from app.updates.app_update import retained_versions, prepare_rollback, cleanup_installed, GITEE, find_update, cached_package, defer_update, VERSION, latest_release, stage_update, launch_installer
except ImportError as exc:  # pragma: no cover
    if sys.stderr is None:
        raise
    sys.stderr.write(
        "\n缺少依赖：%s\n"
        "请在当前目录执行：\n"
        "  python scripts/bootstrap_deps.py\n\n"
        % exc
    )
    raise


# ----------------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------------
APP_NAME = "INFINILOG"
BAUD_RATES = [
    "9600", "19200", "38400", "57600", "115200",
    "230400", "460800", "921600", "1000000", "2000000",
]
PROTOCOLS = ["JustFloat", "FireWater", "RawData"]
RAW_BUFFER_LIMIT = 262144
CONFIG_PATH = os.path.join(_HERE, "infinilog_config.json")
HISTORY_PATH = os.path.join(_HERE, "infinilog_history.npz")
CRASH_LOG = os.path.join(_HERE, "infinilog_crash.log")
ICON_PATH = os.path.join(
    getattr(sys, "_MEIPASS", os.path.join(_HERE, "assets")), "INFINILOG.ico"
)
CHANNEL_MIME = "application/x-infinilog-channel"
COLORS = [
    "#ff4d4f", "#00d4ff", "#ffd166", "#52c41a", "#ff4dd2", "#ff9f43",
    "#4d8dff", "#e6edf3", "#b388ff", "#00e5a0", "#ff7a00", "#7cf5ff",
    "#f759ab", "#95de64", "#ffc53d", "#40a9ff", "#ff85c0", "#d3adf7",
    "#8b5a2b", "#8faadc", "#ec7147", "#03a9a0", "#849900", "#a433bf",
    "#ffb8a1", "#4e65dd", "#b5f3ca", "#c98f00", "#b64974", "#b0bec5", "#f7ff70", "#dc6969",
]


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def channel_color(index: int) -> str:
    return COLORS[index % len(COLORS)]


def ignore_auto_range(item) -> None:
    """让十字线/文本/标记不参与 pyqtgraph 的自动缩放。"""
    try:
        item.dataBounds = lambda *args, **kwargs: None
    except Exception:
        pass


def write_config(path: str, data: dict) -> None:
    write_settings(path, data)


# ----------------------------------------------------------------------------
# 协议解析
# ----------------------------------------------------------------------------
# 右侧通道行
# ----------------------------------------------------------------------------
class PlotNumberEdit(QtWidgets.QDoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setAccelerated(False)

    def textFromValue(self, value):
        text = self.locale().toString(value, "f", self.decimals())
        return text.rstrip("0").removesuffix(self.locale().decimalPoint()) if self.decimals() else text


class SpanText(QtWidgets.QLineEdit):
    """Short readout without rounding the editable value or the plot range."""
    def paintEvent(self, event):
        if self.hasFocus() or self.parent().hasFocus():
            return super().paintEvent(event)
        spin = self.parent()
        seconds = spin.value()
        value, unit = ((seconds * 1e6, " µs") if seconds < .001 else
                       (seconds * 1000, " ms") if seconds < 1 else (seconds, " s"))
        painter = QtGui.QPainter(self)
        painter.setPen(self.palette().text().color())
        for places in (2, 1, 0):
            number = spin.locale().toString(value, "f", places)
            if places:
                number = number.rstrip("0").removesuffix(spin.locale().decimalPoint())
            if self.fontMetrics().horizontalAdvance(number + unit) <= self.width()-4:
                break
        painter.drawText(self.rect().adjusted(2,0,-2,0), QtCore.Qt.AlignmentFlag.AlignCenter, number + unit)


PANEL_MIME = "application/x-infinilog-panel"


class PanelGrip(QtCore.QObject):
    origin = None
    enabled = True

    def setEnabled(self, enabled):
        self.enabled = enabled
        self.origin = None

    def bind(self, panel, title, *areas):
        self.setParent(panel)
        self.panel, self.title = panel, title
        title.setToolTip(tr("拖动标题栏移动，双击改名", "Drag to move, double-click to rename"))
        title.editingFinished.connect(self.finish)
        self.finish()
        for area in (panel, title, *areas):
            area.installEventFilter(self)

    def finish(self):
        self.title.setReadOnly(True)
        self.title.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)

    def eventFilter(self, obj, event):
        kind = event.type()
        T = QtCore.QEvent.Type
        if kind == T.MouseButtonRelease:
            self.origin = None
        if kind not in (T.MouseButtonPress, T.MouseButtonDblClick, T.MouseMove) or not self.title.isReadOnly():
            return False
        if kind == T.MouseButtonDblClick and obj is self.title:
            self.origin = None
            self.title.setReadOnly(False)
            self.title.setCursor(QtCore.Qt.CursorShape.IBeamCursor)
            self.title.setFocus()
            self.title.selectAll()
            return True
        if self.enabled and kind == T.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
            if obj is self.panel and event.position().y() > self.title.mapTo(self.panel, self.title.rect().bottomLeft()).y()+4:
                return False
            self.origin = event.globalPosition()
            return True
        if (kind == T.MouseMove and self.origin is not None and
                event.buttons() & QtCore.Qt.MouseButton.LeftButton and
                (event.globalPosition()-self.origin).manhattanLength() >= QtWidgets.QApplication.startDragDistance()):
            self.origin = None
            drag = QtGui.QDrag(self.panel)
            data = QtCore.QMimeData()
            data.setData(PANEL_MIME, b"1")
            drag.setMimeData(data)
            drag.exec(QtCore.Qt.DropAction.MoveAction)
            drag.deleteLater()
            return True
        return False


def terminal_lines(batches):
    """Join fragmented serial text before decoding, including split CRLF and UTF-8."""
    pending = bytearray()
    start = source = None
    for ts, direction, chunk in batches:
        if pending and source != direction:
            yield start, source, bytes(pending)
            pending.clear()
        pieces = chunk.split(b"\n")
        for i, piece in enumerate(pieces):
            if not pending:
                start, source = ts, direction
            pending.extend(piece)
            if i < len(pieces)-1:
                yield start, source, bytes(pending).rstrip(b"\r")
                pending.clear()
    if pending:
        yield start, source, bytes(pending).rstrip(b"\r")


def terminal_frames(batches, delimiter, truncated=False):
    """Split the bounded RX preview independently of interleaved TX messages."""
    pending = bytearray()
    rows = []
    start = None
    for ts, direction, chunk in batches:
        if direction != "RX":
            rows.append((ts, direction, chunk))
            continue
        if not pending:
            start = ts
        pending.extend(chunk)
        while (idx := pending.find(delimiter)) >= 0:
            stop = idx + len(delimiter)
            if not truncated:
                frame = bytes(pending[:stop])
                rows.append((start, direction, frame.rstrip(b"\r\n") if delimiter == b"\n" else frame))
            truncated = False
            del pending[:stop]
            start = ts
    return sorted(rows, key=lambda row: row[0])


class ChannelRow(QtWidgets.QWidget):
    renamed = QtCore.Signal(int, str)
    visibility_changed = QtCore.Signal(int, bool)
    color_requested = QtCore.Signal(int)

    def __init__(self, index: int, color: str, name: str, visible: bool = True, parent=None):
        super().__init__(parent)
        self.index = index
        self.color = color
        self._drag_start = None
        self.setToolTip(tr("拖动到子窗口可把该通道加入"))

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(2, 1, 2, 1)
        lay.setSpacing(5)

        self.swatch = QtWidgets.QToolButton()
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self.swatch.setObjectName("channelSwatch")
        self.swatch.setFixedSize(11, 11)
        self.swatch.setToolTip(tr("选择通道颜色", "Choose channel color"))
        self.swatch.clicked.connect(lambda: self.color_requested.emit(self.index))
        self._set_swatch_color(color)

        self.edit = ChannelNameEdit(name)
        self.edit.setReadOnly(True)
        self.edit.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.edit.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.edit.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft)
        self.edit.setMinimumWidth(36)
        self.edit.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.edit.setFrame(False)
        self.edit.setMaxLength(24)
        self.edit.setToolTip(name)
        self.edit.textChanged.connect(self.edit.setToolTip)
        self.edit.setStyleSheet(
            f"QLineEdit {{ background:transparent; border:none; color:{color}; "
            f"font-weight:600; padding:0 2px; }}"
            "QLineEdit:focus { background:#0b1117; border:1px solid #2f81f7; "
            "border-radius:3px; }"
        )
        self.edit.editingFinished.connect(self._commit_name_edit)

        self.value = QtWidgets.QLabel("—")
        self.value.setMinimumWidth(96)
        self.value.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.value.setStyleSheet("font-family:Consolas,monospace;")

        self.check = QtWidgets.QCheckBox()
        self.check.setObjectName("rowCheck")
        self.check.setChecked(bool(visible))
        self.check.setToolTip(tr("在所有波形窗口中显示 / 隐藏"))
        self.check.toggled.connect(self._on_checked)

        lay.addWidget(self.swatch, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.value)
        self.check.hide()

    def _set_swatch_color(self, color: str) -> None:
        self.swatch.setStyleSheet(
            f"QToolButton#channelSwatch {{ background: {color}; border: 0; border-radius: 0; "
            "padding: 0; min-width: 11px; max-width: 11px; min-height: 11px; max-height: 11px; }"
        )

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self.edit.geometry().contains(event.position().toPoint()):
            self._drag_start = None
            self._begin_name_edit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _begin_name_edit(self):
        self.edit.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.edit.setReadOnly(False)
        self.edit.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.edit.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        self.edit.selectAll()

    def _commit_name_edit(self):
        if self.edit.isReadOnly():
            return
        self._emit_rename()
        self._end_name_edit()

    def _end_name_edit(self):
        if self.edit.isReadOnly():
            return
        self.edit.setReadOnly(True)
        self.edit.clearFocus()
        self.edit.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.edit.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_start is None or not (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(event)
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < QtWidgets.QApplication.startDragDistance():
            return
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()
        mime.setData(CHANNEL_MIME, str(self.index).encode("ascii"))
        drag.setMimeData(mime)
        drag.exec(QtCore.Qt.DropAction.CopyAction)
        self._drag_start = None

    def _on_checked(self, visible: bool) -> None:
        self.set_visible_style(visible)
        self.visibility_changed.emit(self.index, bool(visible))

    def set_visible_style(self, visible: bool) -> None:
        color = self.color if visible else "#5d6b7a"
        self._set_swatch_color(color)
        self.edit.setStyleSheet(
            f"QLineEdit {{ background:transparent; border:none; color:{color}; "
            f"font-weight:600; padding:0 2px; }}"
            "QLineEdit:focus { background:#0b1117; border:1px solid #2f81f7; "
            "border-radius:3px; }"
        )
        self.value.setStyleSheet(
            f"color:{'#9fb3c8' if visible else '#4f5d6a'}; font-family:Consolas,monospace;"
        )

    def _emit_rename(self) -> None:
        name = self.edit.text().strip()
        if not name:
            name = tr("通道{}", "Channel {}").format(self.index + 1)
            self.edit.setText(name)
        self.renamed.emit(self.index, name)

    def set_name(self, name: str) -> None:
        self.edit.blockSignals(True)
        self.edit.setText(name)
        self.edit.blockSignals(False)

    def set_value(self, v: float) -> None:
        text = "—" if v is None or not math.isfinite(v) else f"{v:.4f}"
        if self.value.text() != text:
            self.value.setText(text)
            self.value.setToolTip(text)
            width = self.value.fontMetrics().horizontalAdvance(text) + 8
            if width > self.value.minimumWidth():
                self.value.setMinimumWidth(width)


# ----------------------------------------------------------------------------
# 波形窗口（可多个，2×2 网格）
# ----------------------------------------------------------------------------
class ChinesePlotWidget(pg.PlotWidget):
    """带中文右键菜单的 PlotWidget（屏蔽 pyqtgraph 默认英文菜单）。"""

    marker_requested = QtCore.Signal(float)
    auto_y_requested = QtCore.Signal(bool)
    mouse_left = QtCore.Signal()
    zoomed = QtCore.Signal(bool, bool)
    range_fit_requested = QtCore.Signal()
    range_export_requested = QtCore.Signal()
    range_toggle_requested = QtCore.Signal()

    def __init__(self, parent=None):
        axes = {name: ScopeAxis(name) for name in ("bottom", "left")}
        axes["top"] = DecimalAxis("top")
        super().__init__(parent=parent, axisItems=axes)
        self._grid_on = True
        self.paint_cost = 0.0

    def paintEvent(self, event):
        started = time.perf_counter()
        super().paintEvent(event)
        elapsed = time.perf_counter() - started
        # Reserve enough of the next frame for a slow paint immediately.
        # Decay over subsequent fast paints so one spike does not cap FPS.
        previous = getattr(self, "paint_cost", 0.0)
        self.paint_cost = max(min(elapsed, .05), .8 * previous + .2 * min(elapsed, .2))

    def _axis_at(self, scene_pos) -> str:
        try:
            vb = self.getPlotItem().getViewBox()
            r = vb.sceneBoundingRect()
            # 数据区下方是 X 轴，左侧是 Y 轴
            if scene_pos.y() > r.bottom() and scene_pos.x() >= r.left() - 2:
                return "bottom"
            if scene_pos.x() < r.left() and scene_pos.y() <= r.bottom() + 2:
                return "left"
        except Exception:
            pass
        return ""

    def wheelEvent(self, event) -> None:  # noqa: N802
        mods = event.modifiers()
        ctrl = bool(mods & QtCore.Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & QtCore.Qt.KeyboardModifier.AltModifier)
        try:
            axis = self._axis_at(self.mapToScene(event.position().toPoint()))
        except Exception:
            axis = ""
        if axis == "bottom":
            ctrl, alt = True, False
        elif axis == "left":
            ctrl, alt = False, True
        delta = event.angleDelta().y() or event.angleDelta().x() or event.pixelDelta().y() * 2
        if delta == 0:
            event.ignore()
            return
        factor = 1.14 ** (-max(-8., min(8., delta / 120.)))
        vb = self.getPlotItem().getViewBox()
        try:
            center = vb.mapSceneToView(self.mapToScene(event.position().toPoint()))
            cx, cy = float(center.x()), float(center.y())
        except Exception:
            x0, x1 = vb.viewRange()[0]
            y0, y1 = vb.viewRange()[1]
            cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        x0, x1 = vb.viewRange()[0]
        y0, y1 = vb.viewRange()[1]
        zoom_x = ctrl or not alt
        zoom_y = alt or not ctrl
        ranges = {}
        if zoom_x:
            ranges["xRange"] = (cx + (x0-cx)*factor, cx + (x1-cx)*factor)
        if zoom_y:
            ranges["yRange"] = (cy + (y0-cy)*factor, cy + (y1-cy)*factor)
        self.zoomed.emit(zoom_x, zoom_y)
        vb.setRange(padding=0, **ranges)
        event.accept()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.mouse_left.emit()
        super().leaveEvent(event)

    def _event_time(self, event) -> float:
        try:
            scene_pos = self.mapToScene(event.pos())
            return float(self.getPlotItem().getViewBox().mapSceneToView(scene_pos).x())
        except Exception:
            return float(self.getPlotItem().viewRange()[0][1])

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QtWidgets.QMenu(self)

        menu.addAction(
            tr("在此处添加标记…"),
            lambda: self.marker_requested.emit(self._event_time(event)),
        )
        if hasattr(self,"scope_menu"):
            self.scope_menu(menu)
        menu.addAction(tr("显示/隐藏时间段选区"), self.range_toggle_requested.emit)
        menu.addAction(tr("缩放到时间段选区"), self.range_fit_requested.emit)
        menu.addAction(tr("导出时间段选区 CSV…"), self.range_export_requested.emit)
        menu.addSeparator()
        menu.addAction(tr("查看全部"), self.autoRange)

        x_menu = menu.addMenu(tr("X 轴"))
        x_menu.addAction(tr("自动缩放"), lambda: self.enableAutoRange(axis="x"))
        x_menu.addAction(tr("关闭自动缩放"), lambda: self.disableAutoRange(axis="x"))

        y_menu = menu.addMenu(tr("Y 轴"))
        y_menu.addAction(tr("自动缩放"), lambda: self.auto_y_requested.emit(True))
        y_menu.addAction(tr("关闭自动缩放"), lambda: self.auto_y_requested.emit(False))

        mouse_menu = menu.addMenu(tr("鼠标模式"))
        mouse_menu.addAction(
            tr("平移"),
            lambda: self.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.PanMode),
        )
        mouse_menu.addAction(
            tr("框选缩放"),
            lambda: self.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.RectMode),
        )

        grid = menu.addAction(tr("显示网格"))
        grid.setCheckable(True)
        grid.setChecked(self._grid_on)
        grid.toggled.connect(self._toggle_grid)

        menu.addSeparator()
        menu.addAction(tr("导出图片…"), self._export_image)

        menu.exec(event.globalPos())
        event.accept()

    def _toggle_grid(self, enabled: bool) -> None:
        self._grid_on = bool(enabled)
        self.showGrid(x=bool(enabled), y=bool(enabled), alpha=0.34 if enabled else 0.0)
        self.getAxis("top").setGrid(False)

    def _export_image(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "导出波形图片",
            "waveform.png",
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg)",
        )
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".png"
        self.grab().save(path)


class PlotPanel(FrostedCard):
    swap_requested = QtCore.Signal(object, object)
    changed = QtCore.Signal()
    close_requested = QtCore.Signal()
    marker_requested = QtCore.Signal(float)
    marker_delete_requested = QtCore.Signal(float)
    maximize_requested = QtCore.Signal()
    new_requested = QtCore.Signal()

    def __init__(
        self,
        title: str,
        channels: list[int],
        auto_y: bool = True,
        follow: bool = True,
        readout: bool = False,
        crosshair: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.line_channels = {int(x) for x in channels}
        self.bar_channels = set()
        self._bar_render_key = None
        self.channel_names: list[str] = []
        self.channel_colors: list[str] = []
        self.channel_visible: list[bool] = []
        self.curves: dict[int, pg.PlotCurveItem] = {}
        self.readout_items: dict[int, pg.TextItem] = {}
        self._menu_actions: list[QtGui.QAction] = []
        self.menu_checks: list[QtWidgets.QLabel] = []
        self._menu_dirty = True
        self.marker_lines: list[pg.InfiniteLine] = []
        self._last_readout = 0.0
        self.snap_enabled = False
        self.snap_px = 12
        self.snap_near_point = True
        self.snap_mode = "point"
        self.auto_unfollow_zoom = True
        self.auto_unfollow_drag = True
        self._last_mouse_scene = None
        self._display_ts = None
        self.setMinimumHeight(160)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored)
        self.setObjectName("panelCard")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
        self.setAcceptDrops(True)
        self.sources, self.extra = [], []
        self.line_width = 0.0
        self.readout_opacity = 75
        self._build_ui(title, auto_y, follow, readout, crosshair)
        from app.ui.plot_readout import ReadoutLayout
        self.readout_layout = ReadoutLayout(self)

    # ------------------------------------------------------------------ UI
    def _build_ui(self, title: str, auto_y: bool, follow: bool, readout: bool, crosshair: bool) -> None:
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(6, 2, 6, 5)
        v.setSpacing(3)

        header = CardHeader(QtWidgets.QGridLayout)
        self.header_grid = header.layout()
        v.addWidget(header)
        title_group, action_group, option_group, cursor_group = [QtWidgets.QWidget() for _ in range(4)]
        bar, actions, bar2, cursors = [
            QtWidgets.QHBoxLayout(group) for group in (title_group, action_group, option_group, cursor_group)
        ]
        for row in (bar, actions, bar2, cursors):
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)

        self.title_edit = QtWidgets.QLineEdit(title)
        self.title_edit.setObjectName("panelTitle")
        self.title_edit.setMaxLength(32)
        self.title_edit.setMinimumWidth(60)
        self.title_edit.setMaximumWidth(115)
        self.title_edit.setToolTip(tr("波形窗口名称（可改）"))
        self.title_edit.editingFinished.connect(self._title_done)
        bar.addWidget(self.title_edit)

        self.channel_btn = QtWidgets.QToolButton()
        self.channel_btn.setText(tr("通道"))
        self.channel_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.channel_menu = QtWidgets.QMenu(self)
        self.channel_menu.aboutToShow.connect(self._ensure_channel_menu)
        self.channel_btn.setMenu(self.channel_menu)
        bar.addWidget(self.channel_btn)

        self.count_label = QtWidgets.QLabel("0/0")
        self.count_label.setStyleSheet("color:#7d8fa3;")
        bar.addWidget(self.count_label)
        self.grip = PanelGrip()
        self.grip.bind(self, self.title_edit, title_group, action_group, self.count_label)
        self.count_label.setToolTip(tr("已选通道 / 总通道", "Selected / total channels"))
        self.channel_btn.setToolTip(tr("选择曲线与柱形通道", "Select curve and bar channels"))


        self.new_btn = CardAction()
        self.new_btn.setIcon(self.plot_action_icon("add"))
        self.new_btn.setAccessibleName(tr("新建波形窗口", "Add plot"))
        self.new_btn.setToolTip(tr("在它后面新建子窗口"))
        self.new_btn.clicked.connect(self.new_requested.emit)
        actions.addWidget(self.new_btn)

        self.max_btn = CardAction()
        self.max_btn.setIcon(self.plot_action_icon("expand"))
        self.max_btn.setAccessibleName(tr("全屏"))
        self.max_btn.setToolTip(tr("全屏", "Full screen"))
        self.max_btn.clicked.connect(self.maximize_requested.emit)
        actions.addWidget(self.max_btn)

        self.close_btn = CardAction()
        self.close_btn.setIcon(self.plot_action_icon("close"))
        self.close_btn.setAccessibleName(tr("关闭波形窗口", "Close plot"))
        self.close_btn.setToolTip(tr("关闭这个波形窗口"))
        self.close_btn.clicked.connect(self.close_requested.emit)
        actions.addWidget(self.close_btn)
        self.auto_y = QtWidgets.QPushButton()
        self.auto_y.setText("AUTO")
        self.auto_y.setCheckable(True)
        self.auto_y.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self.fit_btn = QtGui.QAction(self.plot_action_icon("fit"), tr("仅适配一次 Y 轴", "Fit Y once"), self.auto_y)
        self.fit_btn.triggered.connect(self.fit)
        self.auto_y.addAction(self.fit_btn)
        self.auto_y.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.ActionsContextMenu)
        self.auto_y.setChecked(bool(auto_y))
        self.auto_y.toggled.connect(self._on_auto_y)
        self.auto_y.setToolTip(tr("左键切换 Y 轴自动缩放，右键仅适配一次", "Toggle automatic Y scaling. Right-click to fit once."))
        bar2.addWidget(self.auto_y)

        self.follow = QtWidgets.QCheckBox(tr("跟随最新"))
        self.follow.setChecked(bool(follow))
        self.follow_width = None
        self.follow.toggled.connect(self._remember_follow_width)
        self.follow.toggled.connect(lambda _: self.changed.emit())
        self.follow.setToolTip(tr("保留时间跨度，跟随最新数据", "Follow latest without changing span"))
        bar2.addWidget(self.follow)

        self.readout = QtWidgets.QPushButton(tr("读数", "Values"))
        self.readout.setCheckable(True)
        self.readout.setToolTip(tr("悬浮读数 · 仅整列吸附时显示该时刻的值，其余显示窗口最右侧采样。中键拖动，中键双击复位。",
                                   "Visible endpoint, except when snapped to a column. Middle-drag to move, double middle-click to reset."))
        self.readout.setChecked(bool(readout))
        self.readout.toggled.connect(self._on_readout_toggled)
        cursors.addWidget(self.readout)

        self.crosshair = QtWidgets.QPushButton(tr("光标", "Cursor"))
        self.crosshair.setCheckable(True)
        self.crosshair.setToolTip(tr("切换光标，点箭头选择自由十字、最近点或整列吸附", "Toggle cursor. Choose free, nearest or column with the arrow."))
        self.crosshair.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.crosshair.customContextMenuRequested.connect(self._cursor_menu)
        self.crosshair.setChecked(bool(crosshair))
        self.crosshair.toggled.connect(self._on_crosshair_toggled)
        cursors.addWidget(self.crosshair)
        arrow = QtWidgets.QToolButton()
        arrow.setArrowType(QtCore.Qt.ArrowType.DownArrow)
        arrow.setToolTip(tr("光标与吸附模式", "Cursor and snapping"))
        arrow.clicked.connect(lambda: self._cursor_menu(self.crosshair.rect().bottomLeft()))
        cursors.addWidget(arrow)
        for button in (arrow, self.readout, self.crosshair):
            button.setObjectName("cursorControl")
            button.setStyleSheet("* { padding: 0px 4px; min-height: 19px; max-height: 19px; border-radius: 4px; }")
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.header_groups = ((title_group, action_group), (option_group, cursor_group))
        self.header_mode = None
        self._layout_header(self.width() - 12)

        self.plot = ChinesePlotWidget()
        self.plot.getPlotItem().hideButtons()
        self.plot.marker_requested.connect(self.marker_requested)
        self.plot.auto_y_requested.connect(self.auto_y.setChecked)
        self.plot.zoomed.connect(self._on_zoomed)
        self.plot.getViewBox().sigXRangeChanged.connect(self._retain_zoom_span)
        self.plot.range_fit_requested.connect(self._fit_region)
        self.plot.range_toggle_requested.connect(self._toggle_region)
        self.plot.setBackground("#0b1016")
        self.plot.viewport().setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.bars = pg.BarGraphItem(x=[], height=[], width=0.65)
        self.plot.addItem(self.bars, ignoreBounds=True)
        self.bars.setZValue(-10)
        self.bar_bounds = pg.PlotCurveItem(pen=pg.mkPen((0, 0, 0, 0)))
        self.plot.addItem(self.bar_bounds)
        self.bar_labels = []
        self._line_interval = None
        self.bar_midline = pg.InfiniteLine(angle=0, movable=False)
        self.plot.addItem(self.bar_midline, ignoreBounds=True)
        self.bar_midline.hide()
        self.bar_center = PlotNumberEdit()
        self.bar_center.setDecimals(6)
        self.bar_center.setFixedWidth(93)
        self.bar_center.setRange(-1e12, 1e12)
        self.bar_center.setPrefix(tr("中线 ", "Baseline "))
        self.bar_center.setSingleStep(0.1)
        self.bar_center.setKeyboardTracking(False)
        self.bar_center.hide()
        self.bar_center.valueChanged.connect(lambda _: self.changed.emit())
        self.bars.hide()
        self.sample_lookup = None
        self.plot.setMenuEnabled(False)
        self.plot._toggle_grid(True)
        # Passing a custom AxisItem also makes it visible in pyqtgraph.
        # Only bar charts need a second horizontal axis.
        self.plot.hideAxis("top")
        self.plot.setCacheMode(QtWidgets.QGraphicsView.CacheModeFlag.CacheNone)
        self.plot.setLabel("bottom", tr("时间"), units="s")
        self.plot.hideAxis("right")
        self.plot.showAxis("left")
        self.plot.setMouseEnabled(x=True, y=True)
        self.plot.setXRange(0, 10, padding=0)
        self.time_slider = TimeRangeSlider()
        self.time_slider.setAccessibleName(tr("历史位置", "History position"))
        self.time_slider.setToolTip(tr("拖动两端缩放，中间平移，End 跳到最新。",
                                       "Drag ends to resize or middle to pan. End jumps to live."))
        self.time_slider.range_edited.connect(self.set_time_view)
        self.time_slider.released_at_end.connect(lambda: self._snap_latest(True))
        self.time_scale = PlotNumberEdit()
        self.time_scale.setObjectName("timeScale")
        self.time_scale.setLineEdit(SpanText(self.time_scale))
        self.time_scale.setFixedWidth(78)
        self.time_scale.setDecimals(6)
        self.time_scale.setRange(0.000001, 3600.0)
        self.time_scale.setSuffix(" s")
        self.time_scale.setSingleStep(0.1)
        self.time_scale.setValue(10)
        self.time_scale.setKeyboardTracking(False)
        self.time_scale.valueChanged.connect(self.set_time_span)
        self.time_scale.setToolTip(tr("点击以秒为单位编辑时间窗", "Click to edit the span in seconds"))
        self.plot.getViewBox().sigXRangeChanged.connect(self._show_time_span)
        self.plot.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.PanMode)
        # 右键拖动在 pyqtgraph 默认是缩放；这里改成不响应，右键只保留菜单
        vb = self.plot.getPlotItem().getViewBox()
        original_drag = vb.mouseDragEvent

        def pan_only(ev, axis=None):
            if ev.button() == QtCore.Qt.MouseButton.RightButton:
                ev.ignore()
                return
            if ev.button() != QtCore.Qt.MouseButton.LeftButton:
                return original_drag(ev, axis)
            if ev.isStart():
                self._pan_axis = axis
                if axis is None:
                    d = ev.pos() - ev.buttonDownPos()
                    if abs(d.x()) > 2.5 * abs(d.y()):
                        self._pan_axis = 0
                    elif abs(d.y()) > 2.5 * abs(d.x()):
                        self._pan_axis = 1
            mode = getattr(self, "_pan_axis", axis)
            if mode != 1:
                self._cancel_follow()
            if mode != 0 and self.auto_y.isChecked():
                self.auto_y.setChecked(False)
            original_drag(ev, mode)
            if ev.isFinish() and mode != 1 and ev.pos().x() < ev.buttonDownPos().x():
                self._snap_latest()

        vb.mouseDragEvent = pan_only
        # 禁止在坐标轴上拖动缩放，避免“拖动变缩放”；坐标轴只用于显示
        for axis_name in ("bottom", "left"):
            try:
                self.plot.getPlotItem().getAxis(axis_name).setAcceptedMouseButtons(
                    QtCore.Qt.MouseButton.NoButton
                )
            except Exception:
                pass
        self.legend = self.plot.addLegend(offset=(8, 8))
        self.legend.setCacheMode(QtWidgets.QGraphicsItem.CacheMode.DeviceCoordinateCache)
        try:
            self.legend.setBrush(pg.mkBrush(12, 18, 26, 210))
            self.legend.setPen(pg.mkPen("#2a3a4b"))
        except Exception:
            pass

        cross_pen = pg.mkPen("#7d8fa3", width=1, style=QtCore.Qt.PenStyle.DashLine)
        self.single_points = pg.ScatterPlotItem(size=6, pen=None)
        self.single_points.setZValue(20)
        self.plot.addItem(self.single_points,ignoreBounds=True)
        self.cross_v = pg.InfiniteLine(angle=90, movable=False, pen=cross_pen)
        self.cross_h = pg.InfiniteLine(angle=0, movable=False, pen=cross_pen)
        for line in (self.cross_v, self.cross_h):
            line.setZValue(30)
            line.setVisible(False)
            ignore_auto_range(line)
            self.plot.addItem(line)
        self.cursor_text = pg.TextItem(
            "",
            color="#ffffff",
            anchor=(0, 1),
            fill=pg.mkBrush(12, 18, 26, 235),
            border=pg.mkPen("#2f81f7", width=1),
        )
        self.cursor_text.setZValue(35)
        self.cursor_text.setVisible(False)
        try:
            font = QtGui.QFont("Microsoft YaHei UI", 9)
            font.setBold(True)
            self.cursor_text.setFont(font)
        except Exception:
            pass
        ignore_auto_range(self.cursor_text)
        self.plot.addItem(self.cursor_text)
        self.snap_dot = pg.ScatterPlotItem(
            size=9,
            pen=pg.mkPen("#ffd166", width=2),
            brush=pg.mkBrush("#ffd166"),
        )
        self.snap_dot.setZValue(45)
        self.snap_dot.setVisible(False)
        self.plot.addItem(self.snap_dot)
        self.latest_line = pg.InfiniteLine(
            angle=90,
            movable=False,
            pen=pg.mkPen("#00e5a0", width=2),
        )
        self.latest_line.setZValue(18)
        self.latest_line.setVisible(False)
        ignore_auto_range(self.latest_line)
        self.plot.addItem(self.latest_line)
        self.region = pg.LinearRegionItem(
            values=(0.0, 1.0),
            movable=True,
            brush=pg.mkBrush(47, 129, 247, 38),
            pen=pg.mkPen("#4da3ff", width=1),
        )
        self.region.setZValue(16)
        self.region.setVisible(False)
        ignore_auto_range(self.region)
        self.plot.addItem(self.region)
        self.plot.scene().sigMouseMoved.connect(self._on_mouse_moved)
        self.plot.mouse_left.connect(self._hide_crosshair)
        self.plot.disableAutoRange(axis="y")
        self._last_y_fit = None
        self._next_y_update = 0.0
        self._y_shrink_since = None
        v.addWidget(self.plot, 1)
        navigator = QtWidgets.QHBoxLayout()
        navigator.setSpacing(5)
        for control, minimum in ((self.time_scale, 65), (self.bar_center, 56)):
            control.setMinimumWidth(minimum)
            control.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        navigator.addWidget(self.time_scale)
        navigator.addWidget(self.bar_center)
        navigator.addWidget(self.time_slider, 1)
        v.addLayout(navigator)

    def set_time_view(self, start, end):
        self.follow.setChecked(False)
        self.plot.setXRange(start, end, padding=0)

    def set_time_span(self, span):
        start, end = self.plot.viewRange()[0]
        if self.follow.isChecked():
            self.follow_width = span
            anchor = end
        else:
            anchor = (start + end + span) / 2
        self.plot.setXRange(anchor - span, anchor, padding=0)

    def _show_time_span(self, _view, interval):
        span = interval[1] - interval[0]
        if (math.isfinite(span) and abs(self.time_scale.value() - span) >= .0000005
                and not self.time_scale.lineEdit().isModified()):
            with QtCore.QSignalBlocker(self.time_scale):
                self.time_scale.setValue(span)

    def _retain_zoom_span(self, view, span):
        if self.follow.isChecked() and not self.auto_unfollow_zoom:
            self.follow_width = span[1] - span[0]

    def _remember_follow_width(self, enabled):
        if enabled:
            start, end = self.plot.viewRange()[0]
            self.follow_width = end - start

    def apply_theme(self, theme):
        accent, _, _, background = SKINS[theme]
        studio = theme != "classic"
        self.frosted = studio
        self.update()
        self.plot.setBackground(background)
        self.plot.viewport().setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent,
                                          QtGui.QColor(background).alpha() == 255)
        ink = "#253752" if QtGui.QColor(background).lightness() > 150 else "#cfd8dc"
        self.action_ink = ink
        for button, kind in ((self.new_btn,"add"),(self.close_btn,"close"),
                             (self.max_btn,"restore" if getattr(self,"expanded",False) else "expand")):
            button.setIcon(plot_action_icon(kind,ink))
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.setTickFont(chart_font(self.font()))
            axis.setPen(SKINS[theme][2])
            axis.setTextPen(ink)
            axis.label.setDefaultTextColor(QtGui.QColor(ink))
        self.time_slider.accent = QtGui.QColor(accent)
        on_accent = "#101925" if self.time_slider.accent.lightness() > 145 else "white"
        self.auto_y.setStyleSheet(
            "QPushButton { padding: 1px 6px; min-height: 17px; font-weight:600; border-radius:5px; }"
            f"QPushButton:checked {{ color:{on_accent}; background:{accent}; border:1px solid {accent}; }}")
        self.region.setBrush(pg.mkBrush(*self.time_slider.accent.getRgb()[:3], 38))
        for handle in self.region.lines:
            handle.setPen(pg.mkPen(accent))
        self.time_slider.update()

    def minimumSizeHint(self):  # noqa: N802
        hint = super().minimumSizeHint()
        if hasattr(self, "header_groups"):
            width = max(group.minimumSizeHint().width() for pair in self.header_groups for group in pair)
            hint.setWidth(max(hint.width(), width + 12))
        return hint

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "header_groups"):
            self._layout_header(event.size().width() - 12)

    def _layout_header(self, width: int) -> None:
        self.count_label.setVisible(width >= 330)
        mode = tuple(
            left.minimumSizeHint().width() + right.minimumSizeHint().width() + 5 <= width
            for left, right in self.header_groups
        )
        if mode == self.header_mode:
            return
        self.header_mode = mode
        row = 0
        for i, (left, right) in enumerate(self.header_groups):
            self.header_grid.removeWidget(left)
            self.header_grid.removeWidget(right)
            if mode[i]:
                self.header_grid.addWidget(left, row, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
                alignment = QtCore.Qt.AlignmentFlag.AlignRight
                self.header_grid.addWidget(right, row, 1, alignment)
                row += 1
            else:
                self.header_grid.addWidget(left, row, 0, 1, 2, QtCore.Qt.AlignmentFlag.AlignLeft)
                self.header_grid.addWidget(right, row + 1, 0, 1, 2, QtCore.Qt.AlignmentFlag.AlignRight)
                row += 2

    def _toggle_region(self) -> None:
        if self.region.isVisible():
            self.region.setVisible(False)
        else:
            x0, x1 = self.plot.viewRange()[0]
            width = max(1e-6, x1 - x0)
            self.region.setRegion((x0 + width * 0.15, x1 - width * 0.15))
            self.region.setVisible(True)
        self.changed.emit()

    def _fit_region(self) -> None:
        if not self.region.isVisible():
            return
        x0, x1 = self.region.getRegion()
        if x1 <= x0:
            return
        self.plot.setXRange(float(x0), float(x1), padding=0)
        self.fit()

    def _on_auto_y(self, enabled: bool) -> None:
        self.plot.disableAutoRange(axis="y")
        self._last_y_fit = None
        self._next_y_update = 0.0
        self._y_shrink_since = None
        self.changed.emit()

    def _visible_line_bounds(self):
        """Measure the clipped line, never the full off-screen neighbour."""
        x0, x1 = self.plot.viewRange()[0]
        for curve in self.curves.values():
            if not curve.isVisible():
                continue
            x, y = curve.getData()
            if x is None or not len(x) or x[-1] < x0 or x[0] > x1:
                continue
            if x[0] >= x0 and x[-1] <= x1:
                yield curve.dataBounds(1)
                continue
            start = x.searchsorted(x0)
            stop = x.searchsorted(x1, side="right")
            visible = y[start:stop]
            finite = visible[np.isfinite(visible)]
            if finite.size:
                yield float(finite.min()), float(finite.max())
            for bound, index in ((x0, start), (x1, stop)):
                if 0 < index < len(x) and x[index-1] < bound < x[index]:
                    value = float(np.interp(bound, x[index-1:index+1], y[index-1:index+1]))
                    if math.isfinite(value):
                        yield value, value
        for curve in self.extra:
            if curve.isVisible():
                yield curve.dataBounds(1)

    def update_auto_y(self, now=None):
        if not self.auto_y.isChecked():
            return
        now = time.perf_counter() if now is None else now
        if now < self._next_y_update:
            return
        self._next_y_update = now + 0.12
        bounds = [(lo, hi) for lo, hi in self._visible_line_bounds()
                  if lo is not None and hi is not None and math.isfinite(lo) and math.isfinite(hi)]
        heights = self.bars.opts.get("height", [])
        if self.bars.isVisible() and len(heights):
            center = self.bar_center.value()
            bounds.append((center + min(0, *heights), center + max(0, *heights)))
        if not bounds:
            return
        lo, hi = min(pair[0] for pair in bounds), max(pair[1] for pair in bounds)
        width = hi - lo
        pad = max(width * 0.20, max(abs(lo), abs(hi), 1e-5) * 0.003)
        target = (lo - pad, hi + pad)
        previous = self._last_y_fit
        if previous is not None and previous[0] <= lo <= hi <= previous[1]:
            if target[1] - target[0] >= (previous[1] - previous[0]) * 0.6:
                self._y_shrink_since = None
                return
            if self._y_shrink_since is None:
                self._y_shrink_since = now
                return
            if now - self._y_shrink_since < 1.0:
                return
        self._y_shrink_since = None
        self.plot.setYRange(*target, padding=0)
        self._last_y_fit = target

    def _on_zoomed(self, x_changed: bool, y_changed: bool) -> None:
        # 手动缩放 Y 时关闭自动 Y，否则下一帧会被自动范围覆盖
        if y_changed and self.auto_y.isChecked():
            self.auto_y.blockSignals(True)
            self.auto_y.setChecked(False)
            self.auto_y.blockSignals(False)
            self.plot.disableAutoRange(axis="y")
            self.changed.emit()
        # 只有改变 X 轴（平移/横向缩放）才取消跟随；Alt+滚轮只缩 Y 不影响
        if x_changed and self.auto_unfollow_zoom and self.follow.isChecked():
            self.follow.blockSignals(True)
            self.follow.setChecked(False)
            self.follow.blockSignals(False)
            self.changed.emit()

    def _cursor_menu(self, pos):
        menu = QtWidgets.QMenu(self)
        main = self.window()
        for name, mode in [(tr("自由十字", "Free crosshair"), None), (tr("最近一点","Nearest point"), "point"),
                           (tr("X 轴全曲线", "All curves on X"), "all")]:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(mode == (self.snap_mode if self.snap_enabled else None))
            def choose(_, value=mode):
                self.crosshair.setChecked(True)
                if value is None:
                    main.snap_cb.setChecked(False)
                else:
                    main.snap_mode_combo.setCurrentIndex(main.snap_mode_combo.findData(value))
                    main.snap_cb.setChecked(True)
                    main._on_snap_changed()
            action.triggered.connect(choose)
        menu.addAction(tr("通道设置…","Channel settings…"),lambda: main._show_settings("channels"))
        menu.exec(self.crosshair.mapToGlobal(pos))
        menu.deleteLater()

    def _on_crosshair_toggled(self, enabled: bool) -> None:
        if not enabled:
            self._hide_crosshair()
        self.changed.emit()

    def _column_active(self):
        return (self.crosshair.isChecked() and self.snap_enabled and self.snap_mode == "all"
                and self._last_mouse_scene is not None and self.snap_dot.isVisible())

    def _show_sample(self, x, *, endpoint=False):
        if not self.readout.isChecked():
            return
        start, end = self.plot.viewRange()[0]
        sample = self.sample_lookup(x) if self.sample_lookup else None
        if sample is not None:
            self._update_readouts(sample[0], np.asarray(sample[1])[:, None], self.channel_visible)
        else:
            for key, item in self.readout_items.items():
                if key >= 0:
                    item.hide()
        self._update_math_readings(start, end, None if endpoint else x)

    def _hide_crosshair(self) -> None:
        if self._last_mouse_scene is not None:
            self._show_sample(self.plot.viewRange()[0][1], endpoint=True)
        for line in (self.cross_v, self.cross_h):
            line.setVisible(False)
        self.cursor_text.setVisible(False)
        self.snap_dot.setVisible(False)
        self.snap_dot.setData([], [])
        self._last_mouse_scene = None

    def set_interaction_options(self, zoom_unfollow: bool, drag_unfollow: bool) -> None:
        self.auto_unfollow_zoom = bool(zoom_unfollow)
        self.auto_unfollow_drag = bool(drag_unfollow)

    def set_snap(self, enabled: bool, px: int, near_point: bool = True, mode: str = "point") -> None:
        was_column = self._column_active()
        self.snap_enabled = bool(enabled)
        self.snap_px = max(4, min(60, int(px)))
        self.snap_near_point = bool(near_point)
        self.snap_mode = mode if mode in ("point", "all") else "point"
        self.crosshair.setText((tr("整列", "Column") if self.snap_mode == "all" else tr("最近点", "Nearest"))
                               if self.snap_enabled else tr("十字", "Crosshair"))
        if was_column and not self._column_active():
            self._show_sample(self.plot.viewRange()[0][1], endpoint=True)
        if not self.snap_enabled:
            self.snap_dot.setVisible(False)
            self.snap_dot.setData([], [])

    def _nearest_point(self, scene_pos):
        vb = self.plot.getPlotItem().getViewBox()
        view_pos = vb.mapSceneToView(scene_pos)
        try:
            cursor_x = float(view_pos.x())
        except Exception:
            return None
        best = None
        best_dist = float(self.snap_px) ** 2
        for idx, curve in self.curves.items():
            if idx >= len(self.channel_visible) or not self.channel_visible[idx]:
                continue
            x, y = curve.getData()
            if x is None or y is None or len(x) < 1:
                continue
            x = np.asarray(x)
            y = np.asarray(y)
            j = int(np.searchsorted(x, cursor_x))
            for k in range(max(0, j - 2), min(len(x), j + 3)):
                yy = float(y[k])
                if not math.isfinite(yy):
                    continue
                pt = vb.mapViewToScene(QtCore.QPointF(float(x[k]), yy))
                dx = pt.x() - scene_pos.x()
                dy = pt.y() - scene_pos.y()
                dist = dx * dx + dy * dy
                if dist < best_dist:
                    best_dist = dist
                    name = self.channel_names[idx] if idx < len(self.channel_names) else tr("通道{}", "Channel {}").format(idx + 1)
                    best = (float(x[k]), yy, name, yy)
        return best

    def _visible_values_at_x(self, x: float):
        vals = []
        for idx, curve in self.curves.items():
            if idx >= len(self.channel_visible) or not self.channel_visible[idx]:
                continue
            xa, ya = curve.getData()
            if xa is None or ya is None or len(xa) < 1:
                continue
            xa = np.asarray(xa)
            ya = np.asarray(ya)
            j = int(np.searchsorted(xa, x))
            best = None
            for k in (max(0, j - 1), min(len(xa) - 1, j)):
                yy = float(ya[k])
                if math.isfinite(yy):
                    if best is None or abs(float(xa[k]) - x) < abs(float(xa[best]) - x):
                        best = k
            if best is None:
                continue
            name = self.channel_names[idx] if idx < len(self.channel_names) else tr("通道{}", "Channel {}").format(idx + 1)
            vals.append((name, float(xa[best]), float(ya[best])))
        return vals

    def _on_mouse_moved(self, scene_pos) -> None:
        if not self.crosshair.isChecked() or self.readout_layout.drag is not None:
            return
        if not self.plot.getViewBox().sceneBoundingRect().contains(scene_pos):
            self._hide_crosshair()
            return
        self._last_mouse_scene = scene_pos
        vb = self.plot.getPlotItem().getViewBox()
        p = vb.mapSceneToView(scene_pos)
        x0, x1 = vb.viewRange()[0]
        y0, y1 = vb.viewRange()[1]

        if self.snap_enabled and self.snap_mode == "all":
            x = float(p.x())
            sample = self.sample_lookup(x) if self.sample_lookup else None
            if sample is not None:
                x, values = sample
                pts = [(self.channel_names[i], x, float(values[i]))
                       for i in sorted(self.curves) if i < len(values) and self.channel_visible[i]
                       and math.isfinite(values[i])]
            else:
                pts = []
            for spec, curve in zip(self.sources, self.extra):
                xs, ys = curve.getData()
                if xs is None or not len(xs) or not xs[0] <= x <= xs[-1]:
                    continue
                j = int(np.searchsorted(xs,x))
                if j and x-xs[j-1] <= xs[j]-x:
                    j -= 1
                if math.isfinite(ys[j]):
                    pts.append((scope_tools.label(spec),float(xs[j]),float(ys[j])))
            self.cross_v.setPos(x)
            self.cross_v.setVisible(True)
            self.cross_h.setVisible(False)
            if pts:
                text = f"X = {x:.6f} s"
                for name, at, value in pts:
                    text += f"\n{name}  {decimal_text(value)}"
                    if abs(at-x)>1e-6:
                        text += f"  ({at:.6f} s)"
                self.snap_dot.setData([q[1] for q in pts], [q[2] for q in pts])
                self.snap_dot.setVisible(True)
            else:
                text = f"X = {x:.6f} s"
                self.snap_dot.setVisible(False)
                self.snap_dot.setData([], [])
            self._show_sample(x if pts else x1, endpoint=not pts)
            self.cursor_text.setText(f"X = {x:.6f} s" if self.readout.isChecked() else text)
            try:
                self.cursor_text.setAnchor((0, 1))
            except Exception:
                pass
            self.cursor_text.setPos(x0 + (x1 - x0) * 0.01, y0 + (y1 - y0) * 0.03)
            self.cursor_text.setVisible(True)
            return

        snap = self._nearest_point(scene_pos) if self.snap_enabled else None
        if snap is not None:
            x, y, name, value = snap
            text = f"{name}\n{tr('时间')} {x:.3f} s   {tr('数值')} {decimal_text(value)}"
            self.snap_dot.setData([x], [y])
            self.snap_dot.setVisible(True)
        else:
            x, y = float(p.x()), float(p.y())
            text = f"{tr('时间')} {x:.3f} s   {tr('数值')} {decimal_text(y)}"
            self.snap_dot.setVisible(False)
            self.snap_dot.setData([], [])
        self.cross_v.setPos(x)
        self.cross_h.setPos(y)
        self.cross_v.setVisible(True)
        self.cross_h.setVisible(True)
        self.cursor_text.setText(text)

        if snap is not None and self.snap_near_point:
            dx = (x1 - x0) * 0.02
            dy = (y1 - y0) * 0.035
            ax, ay = 0, 1
            tx, ty = x + dx, y + dy
            if x > x0 + (x1 - x0) * 0.65:
                tx, ax = x - dx, 1
            if y > y0 + (y1 - y0) * 0.78:
                ty, ay = y - dy, 0
            tx = max(x0 + (x1 - x0) * 0.01, min(x1 - (x1 - x0) * 0.01, tx))
            ty = max(y0 + (y1 - y0) * 0.01, min(y1 - (y1 - y0) * 0.01, ty))
            try:
                self.cursor_text.setAnchor((ax, ay))
            except Exception:
                pass
            self.cursor_text.setPos(tx, ty)
        else:
            try:
                self.cursor_text.setAnchor((0, 1))
            except Exception:
                pass
            self.cursor_text.setPos(x0 + (x1 - x0) * 0.01, y0 + (y1 - y0) * 0.03)
        self.cursor_text.setVisible(True)

    def _snap_latest(self, force=False):
        latest = getattr(self, "_live_edge", None)
        if latest is None:
            return
        start, end = self.plot.viewRange()[0]
        span = end - start
        tolerance = 10 * span / max(1, self.plot.getViewBox().width())
        if force or end >= latest - tolerance:
            self.follow.setChecked(True)
            self.follow_width = span
            self.plot.setXRange(latest-span, latest, padding=0)

    def _cancel_follow(self) -> None:
        # 拖动是否取消“跟随最新”由设置决定
        if self.auto_unfollow_drag and self.follow.isChecked():
            self.follow.blockSignals(True)
            self.follow.setChecked(False)
            self.follow.blockSignals(False)
            self.changed.emit()

    def _on_readout_toggled(self, enabled: bool) -> None:
        if enabled:
            if self._last_mouse_scene is not None:
                self._on_mouse_moved(self._last_mouse_scene)
            if not self._column_active():
                self._show_sample(self.plot.viewRange()[0][1], endpoint=True)
        else:
            for item in self.readout_items.values():
                item.setVisible(False)
        self._rebuild_legend()
        self.changed.emit()

    def _title_done(self) -> None:
        t = self.title_edit.text().strip()
        if not t:
            t = tr("波形")
            self.title_edit.setText(t)
        self.changed.emit()

    def title(self) -> str:
        return self.title_edit.text().strip() or tr("波形")

    plot_action_icon = staticmethod(plot_action_icon)

    @property
    def channel_indices(self):
        return self.line_channels | self.bar_channels

    def _has_math_bars(self):
        return any(spec.get("display") == "bar" for spec in self.sources)

    def _update_bar_controls(self, visible=None):
        visible = self.channel_visible if visible is None else visible
        enabled = self._has_math_bars() or any(i < len(visible) and visible[i] for i in self.bar_channels)
        if self.bars.isVisible() != enabled:
            self.bars.setVisible(enabled)
            self.bar_center.setVisible(enabled)
            self.bar_midline.setVisible(enabled)
            self.plot.showAxis("top", enabled)
            if not enabled:
                self._bar_render_key = None
                for label in self.bar_labels:
                    label.hide()
                self.bar_bounds.setData([], [])

    def update_bars(self, values, visible, interval):
        entries = [(self.channel_names[i], self.channel_colors[i], float(values[i]))
                   for i in sorted(self.bar_channels) if i < len(values) and visible[i]]
        for spec, curve in zip(self.sources, self.extra):
            if spec.get("display") == "bar":
                entries.append((scope_tools.label(spec), curve.opts["pen"].color().name(),
                                scope_tools.math_value(spec, values)))
        left, right = interval
        width = (right - left) / max(len(entries), 1)
        slots = [left + (n + 0.5) * width for n in range(len(entries))]
        center = self.bar_center.value()
        key = (interval, center, tuple(entries))
        if key == self._bar_render_key:
            return
        self._bar_render_key = key
        xs, heights, colors = [], [], []
        while len(self.bar_labels) < len(entries):
            label = pg.TextItem(anchor=(0.5, 1))
            self.plot.addItem(label, ignoreBounds=True)
            self.bar_labels.append(label)
        for n, (x, (_, ink, value)) in enumerate(zip(slots, entries)):
            label = self.bar_labels[n]
            label.setColor(ink)
            label.setText(decimal_text(value))
            label.setPos(x, max(center, value) if math.isfinite(value) else center)
            label.show()
            if math.isfinite(value):
                xs.append(x)
                heights.append(value - center)
                color = QtGui.QColor(ink)
                color.setAlpha(85)
                colors.append(pg.mkBrush(color))
        for label in self.bar_labels[len(entries):]:
            label.hide()
        self.bars.setOpts(x=xs, y0=center, height=heights, width=0.78 * width, brushes=colors)
        self.bar_midline.setValue(center)
        if xs:
            self.bar_bounds.setData([xs[0], xs[-1]], [center, center])
        else:
            self.bar_bounds.setData([], [])
        self.plot.getAxis("top").setTicks([[(x, entry[0]) for x, entry in zip(slots, entries)],
                                           [(left + n * width, "") for n in range(len(entries) + 1)]])

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if (event.mimeData().hasFormat(CHANNEL_MIME) or event.mimeData().hasFormat(PANEL_MIME)
                or isinstance(event.source(),scope_tools.SourceTree)):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if isinstance(event.source(),scope_tools.SourceTree) and event.mimeData().hasFormat(scope_tools.SOURCE_MIME):
            try:
                scope_tools.configure(self,[*self.sources,event.source().spec])
                event.acceptProposedAction()
            except ValueError as exc:
                QtWidgets.QMessageBox.warning(self,"INFINILOG",str(exc))
            return
        if event.mimeData().hasFormat(PANEL_MIME) and isinstance(event.source(), PlotPanel):
            self.swap_requested.emit(event.source(), self)
            event.acceptProposedAction()
            return
        if not event.mimeData().hasFormat(CHANNEL_MIME):
            super().dropEvent(event)
            return
        try:
            idx = int(bytes(event.mimeData().data(CHANNEL_MIME)).decode("ascii"))
        except (TypeError, ValueError):
            return
        if 0 <= idx < len(self.channel_names):
            self.select_channels(set(self.channel_indices) | {idx})
            event.acceptProposedAction()

    def set_maximized(self, active: bool) -> None:
        self.expanded = active
        self.max_btn.setIcon(self.plot_action_icon("restore" if active else "expand", getattr(self,"action_ink","#b7c9e2")))
        self.max_btn.setAccessibleName(tr("分屏") if active else tr("全屏"))
        self.max_btn.setToolTip(tr("还原", "Restore") if active else tr("全屏", "Full screen"))

    def set_closable(self, closable: bool) -> None:
        self.close_btn.setVisible(bool(closable))

    def set_markers(self, markers: list[dict], show_lines: bool = True, show_labels: bool = True) -> None:
        for line in self.marker_lines:
            self.plot.removeItem(line)
        self.marker_lines.clear()
        if not show_lines:
            return
        for m in markers:
            try:
                t = float(m.get("t", 0.0))
            except (TypeError, ValueError):
                continue
            label = str(m.get("label", "")) if show_labels else ""
            try:
                line = pg.InfiniteLine(
                    pos=t,
                    angle=90,
                    movable=False,
                    pen=pg.mkPen("#ffd166", width=1, style=QtCore.Qt.PenStyle.DashLine),
                    label=label or None,
                    labelOpts={"position": 0.92, "color": "#ffd166"},
                )
            except Exception:
                line = pg.InfiniteLine(
                    pos=t,
                    angle=90,
                    movable=False,
                    pen=pg.mkPen("#ffd166", width=1, style=QtCore.Qt.PenStyle.DashLine),
                )
            line.setZValue(40)
            ignore_auto_range(line)
            try:
                line.setHoverPen(pg.mkPen("#ffd166", width=3, style=QtCore.Qt.PenStyle.DashLine))
            except Exception:
                pass
            line.sigClicked.connect(
                lambda _line, ev, marker_t=t: self._on_marker_line_clicked(marker_t, ev)
            )
            self.plot.addItem(line)
            line.show()
            self.marker_lines.append(line)

    def _on_marker_line_clicked(self, t: float, event) -> None:
        try:
            if event.button() != QtCore.Qt.MouseButton.RightButton:
                return
            menu = QtWidgets.QMenu(self)
            action = menu.addAction(tr("删除此标记"))
            action.triggered.connect(lambda: self.marker_delete_requested.emit(float(t)))
            menu.exec(event.screenPos())
        except Exception:
            pass

    # ------------------------------------------------------------- channels
    def set_channels(self, count: int, names: list[str], colors: list[str], visible: list[bool]) -> None:
        count = max(1, min(int(count), MAX_CHANNELS))
        self.channel_names = list(names[:count])
        self.channel_colors = list(colors[:count])
        self.channel_visible = list(visible[:count])
        self._menu_dirty = True
        self._rebuild_curves()
        self._update_bar_controls()
        self._update_count()

    @property
    def menu_actions(self):
        self._ensure_channel_menu()
        return self._menu_actions

    def _ensure_channel_menu(self) -> None:
        if not self._menu_dirty:
            return
        self.channel_menu.clear()
        self._menu_actions.clear()
        self.menu_checks = []
        n = len(self.channel_names)
        for i in range(n):
            row = QtWidgets.QWidget(self.channel_menu)
            layout = QtWidgets.QHBoxLayout(row)
            layout.setContentsMargins(3, 0, 3, 0)
            name = QtWidgets.QLabel(self.channel_names[i])
            layout.addWidget(name, 1)
            for title, target in ((tr("曲线", "Line"), self.line_channels), (tr("柱形", "Bar"), self.bar_channels)):
                cb = QtWidgets.QCheckBox(title)
                cb.setObjectName("chanMenuCheck")
                cb.setChecked(i in target)
                cb.toggled.connect(lambda checked, idx=i, lines=target is self.line_channels:
                                   self._toggle_channel(idx, checked, lines))
                layout.addWidget(cb)
            act = QtWidgets.QWidgetAction(self.channel_menu)
            act.setDefaultWidget(row)
            self.channel_menu.addAction(act)
            self._menu_actions.append(act)
            self.menu_checks.append(name)
        if hasattr(self.plot,"scope_menu"):
            self.channel_menu.addAction(tr("数据源","Data sources"), self.open_sources)
        self.channel_menu.addSeparator()
        all_act = self.channel_menu.addAction(tr("全选"))
        all_act.triggered.connect(lambda: self.select_channels(range(n)))
        none_act = self.channel_menu.addAction(tr("清空"))
        none_act.triggered.connect(lambda: self.select_channels([]))
        self.channel_menu.addAction(tr("通道设置…", "Channel settings…"),
                                    lambda: self.window()._show_settings("channels"))
        self._menu_dirty = False

    def _toggle_channel(self, index: int, checked: bool, line: bool) -> None:
        target = self.line_channels if line else self.bar_channels
        if checked:
            target.add(index)
            if index < len(self.channel_visible) and not self.channel_visible[index]:
                self.window()._on_visibility(index,True)
        else:
            target.discard(index)
        if line:
            self._rebuild_curves()
        else:
            self._rebuild_legend()
        self._update_bar_controls()
        self._update_count()
        self.changed.emit()

    def select_channels(self, indices) -> None:
        selected = {int(i) for i in indices if 0 <= int(i) < MAX_CHANNELS}
        added = selected - self.channel_indices
        self.line_channels = (self.line_channels & selected) | added
        self.bar_channels.intersection_update(selected)
        self._menu_dirty = True
        self._rebuild_curves()
        self._update_bar_controls()
        self._update_count()
        self.changed.emit()

    def _update_count(self) -> None:
        n = len(self.channel_names)
        extra = len(self.sources)
        selected = sum(0 <= i < n for i in self.channel_indices)
        self.channel_btn.setText(tr("通道 {}", "Channels {}").format(selected + extra))
        self.count_label.setText(f"{selected}/{n}" + (f" +{extra}" if extra else ""))
        self.count_label.setToolTip(tr("已选串口通道 / 全部串口通道 + 附加通道", "Selected serial / total serial + overlays"))
        self._layout_header(self.width() - 12)

    def _rebuild_curves(self) -> None:
        self._display_ts = None
        self.single_points.hide()
        for curve in self.curves.values():
            self.plot.removeItem(curve)
        for item in self.readout_items.values():
            self.plot.removeItem(item)
        self.curves.clear()
        self.readout_items.clear()
        for idx in sorted(self.line_channels):
            if idx >= len(self.channel_names):
                continue
            color = self.channel_colors[idx] if idx < len(self.channel_colors) else channel_color(idx)
            curve = pg.PlotCurveItem(pen=pg.mkPen(color, width=1.5), connect="finite")
            self.plot.addItem(curve)
            if idx < len(self.channel_visible):
                curve.setVisible(bool(self.channel_visible[idx]))
            self.curves[idx] = curve

            self._add_reading(idx, color)
        self._rebuild_legend()

    def _add_reading(self, idx, color):
        label = pg.TextItem(
            "",
            color=color,
            anchor=(1, 0.5),
            fill=pg.mkBrush(10, 16, 22, round(2.55*self.readout_opacity)),
            border=None,
        )
        label.setZValue(100)
        ignore_auto_range(label)
        try:
            label.setFont(QtGui.QFont("Consolas", 9))
        except Exception:
            pass
        label.setVisible(False)
        self.plot.addItem(label)
        # Anchor the overlay in viewport pixels, outside the moving data transform.
        label.setParentItem(self.plot.getViewBox())
        self.readout_items[idx] = label

    def _update_math_readings(self, start, end, cursor=None):
        # Use the visible endpoint, never a rendering neighbour outside the view.
        changed = False
        for j, (spec, curve) in enumerate(zip(self.sources, self.extra)):
            if spec.get("display") == "bar":
                continue
            key = -1 - j
            x, y = curve.getData()
            last = int(np.searchsorted(x, end, side="right")) - 1 if x is not None else -1
            if cursor is not None and last >= 0:
                first = int(np.searchsorted(x, start))
                if first <= last:
                    j = min(last, max(first, int(np.searchsorted(x, cursor))))
                    last = j - 1 if j > first and cursor - x[j-1] <= x[j] - cursor else j
            if not self.readout.isChecked() or last < 0 or x[last] < start or not curve.isVisible():
                if key in self.readout_items and self.readout_items[key].isVisible():
                    self.readout_items[key].hide()
                    changed = True
                continue
            if key not in self.readout_items:
                self._add_reading(key, curve.opts["pen"].color())
            item = self.readout_items[key]
            label = decimal_text(float(y[last]))
            text = f"{scope_tools.label(spec)}  {label:>10}"
            if item.toPlainText() != text:
                item.setText(text)
                changed = True
            if not item.isVisible():
                item.show()
                changed = True
        if changed:
            self.readout_layout.arrange()

    def _rebuild_legend(self) -> None:
        self.legend.clear()
        self.legend.hide()

    def update_channel_name(self, index: int, name: str) -> None:
        if 0 <= index < len(self.channel_names):
            self.channel_names[index] = name
            if index < len(self.menu_checks):
                self.menu_checks[index].setText(name)
            self._rebuild_legend()

    # ----------------------------------------------------------------- data
    def update_data(
        self,
        ts: np.ndarray,
        data: np.ndarray,
        visible: list[bool],
        latest_ts: Optional[float] = None,
        channel_rows=None,
        endpoint=None,
    ) -> None:
        if ts is None or not ts.size or data is None:
            return
        last_t = float(ts[0, -1] if ts.ndim == 2 else ts[-1])
        dpr = self.plot.viewport().devicePixelRatioF()
        pixels = self.plot.getViewBox().width() * dpr
        antialias = (ts.shape[-1] <= max(200, pixels)
                     and ts.shape[-1] * len(self.curves) <= 1800
                     and (self.plot.viewport().height() >= 100 or ts.shape[-1] < 200))
        # Cosmetic pens use physical pixels. A single row can disappear when
        # fractional desktop scaling resamples the backing store.
        base_width = self.line_width or (1.5 if antialias else 1.)
        for idx, curve in self.curves.items():
            row = idx if channel_rows is None else channel_rows.get(idx, data.shape[0])
            if row >= data.shape[0] or idx >= len(visible) or not visible[idx]:
                curve.setVisible(False)
                continue
            width = base_width
            if not self.line_width and dpr > 1:
                # Keep dense varying traces on Qt's fast single-pixel path.
                # Extrema sampling may duplicate each point twice, so look
                # for a genuine plateau, not just two equal neighbours.
                values = data[row]
                same = values[1:] == values[:-1]
                if (same[:-1] & same[1:]).any():
                    width = 2.
            if curve.opts["pen"].widthF() != width:
                pen = QtGui.QPen(curve.opts["pen"])
                pen.setWidthF(width)
                curve.setPen(pen)
            if self._display_ts is not ts or not curve.isVisible():
                curve.setVisible(True)
                x_values = ts[row] if ts.ndim == 2 else ts
                finite = bool(np.isfinite(data[row]).all() and np.isfinite(x_values).all())
                curve.setData(x_values, data[row],
                              connect="all" if finite else "finite",
                              skipFiniteCheck=finite, antialias=antialias)
        if ts.size == 1 and self._display_ts is not ts:
            points = []
            for i, curve in self.curves.items():
                x,y = curve.getData()
                if curve.isVisible() and y is not None and len(y) and math.isfinite(y[0]):
                    points.append(dict(pos=(float(x[0]),float(y[0])), brush=curve.opts["pen"].color()))
            self.single_points.setData(spots=points)
            self.single_points.show()
        elif ts.size != 1 and self.single_points.isVisible():
            self.single_points.hide()
        data_changed = self._display_ts is not ts
        self._display_ts = ts

        marker_ts = last_t if latest_ts is None else float(latest_ts)
        view = tuple(tuple(axis) for axis in self.plot.viewRange())
        x0, x1 = view[0]
        marker_visible = x0 <= marker_ts <= x1
        if marker_visible and self.latest_line.value() != marker_ts:
            self.latest_line.setPos(marker_ts)
        if self.latest_line.isVisible() != marker_visible:
            self.latest_line.setVisible(marker_visible)
        if (data_changed or view != getattr(self, "_cursor_view", None)) and self.cursor_text.isVisible():
            if self._last_mouse_scene is not None:
                self._on_mouse_moved(self._last_mouse_scene)
        self._cursor_view = view

        now = time.perf_counter()
        if self.readout.isChecked():
            if self._column_active():
                return
            if now - self._last_readout >= 0.2 or (data_changed and not self.follow.isChecked()):
                self._last_readout = now
                # A clipped line can be visible between samples without a reading.
                if endpoint is not None:
                    if not endpoint.size:
                        for key, item in self.readout_items.items():
                            if key >= 0:
                                item.hide()
                        return
                    data = endpoint
                self._update_readouts(last_t, data, visible, channel_rows)
        else:
            for item in self.readout_items.values():
                item.setVisible(False)

    def _update_readouts(self, last_t: float, data: np.ndarray, visible: list[bool], channel_rows=None) -> None:
        rows = channel_rows if channel_rows is not None else {i:i for i in range(data.shape[0])}
        for i, item in self.readout_items.items():
            if i < 0:
                continue
            show = i in rows and i < len(visible) and visible[i]
            if show:
                label = decimal_text(float(data[rows[i], -1]))
                # A stable value column keeps the card fixed as signs change.
                item.setText(f"{self.channel_names[i]}  {label:>10}")
            if item.isVisible() != show:
                item.setVisible(show)
        self.readout_layout.arrange()

    def fit(self) -> None:
        """只按当前窗口内、当前窗口所选通道的数据缩放 Y，不改 X。"""
        vb = self.plot.getPlotItem().getViewBox()
        ymin = ymax = None
        for lo, hi in self._visible_line_bounds():
            if lo is not None and hi is not None and math.isfinite(lo) and math.isfinite(hi):
                ymin = lo if ymin is None else min(ymin, lo)
                ymax = hi if ymax is None else max(ymax, hi)
        heights = self.bars.opts.get("height", [])
        if self.bars.isVisible() and len(heights):
            base = self.bar_center.value()
            ymin = min(base if ymin is None else ymin, base + min(0, *heights))
            ymax = max(base if ymax is None else ymax, base + max(0, *heights))
        if ymin is None or ymax is None:
            return
        if ymin == ymax:
            pad = max(1.0, abs(ymin) * 0.05)
            ymin -= pad
            ymax += pad
        self.auto_y.blockSignals(True)
        self.auto_y.setChecked(False)
        self.auto_y.blockSignals(False)
        self.plot.disableAutoRange(axis="y")
        vb.setYRange(ymin, ymax, padding=0.05)
        self.changed.emit()

    def clear_data(self, reset_slider=True) -> None:
        self.single_points.hide()
        if reset_slider:
            self.time_slider.sync((0.0, 0.0), (0.0, 0.0))
        self._bar_render_key = None
        self.bars.setOpts(x=[], height=[], brushes=[])
        self.bar_bounds.setData([], [])
        self.plot.getAxis("top").setTicks([])
        for label in self.bar_labels:
            label.hide()
        self._display_ts = None
        self.latest_line.setVisible(False)
        self._hide_crosshair()
        for curve in self.curves.values():
            curve.setData([], [])
        for item in self.readout_items.values():
            item.setVisible(False)

    def to_dict(self) -> dict:
        return {
            "title": self.title(),
            "sources": self.sources,
            "line_channels": sorted(self.line_channels),
            "bar_channels": sorted(self.bar_channels),
            "bar_center": self.bar_center.value(),
            "channels": sorted(int(i) for i in self.channel_indices),
            "auto_y": bool(self.auto_y.isChecked()),
            "follow": bool(self.follow.isChecked()),
            "readout": bool(self.readout.isChecked()),
            "crosshair": bool(self.crosshair.isChecked()),
            "reading_positions": self.readout_layout.positions.copy(),
        }


GUIDE = (
    ("connection", "连接与采集", "Connection and capture",
     "先选端口、波特率和协议，再点连接。也可随时点击左上角 Logo 连接或断开串口。列表默认只显示 USB，蓝牙和虚拟端口可通过「显示所有串口」查看。JustFloat 用于浮点帧，FireWater 用于 CSV 文本，RawData 用于查看字节。无设备时点连接侧栏底部的「演示数据」。冻结画面可继续接收和录制，断开连接可结束采集。",
     "Click the top-left logo to toggle serial from any page. Select a port, bitrate and protocol, then Connect. Show all ports includes Bluetooth and virtual serial ports. Use JustFloat for floating-point frames, FireWater for CSV text, and RawData for bytes. Demo works without hardware. Freeze keeps acquisition and recording running. Disconnect ends capture."),
    ("navigation", "工作台与模板", "Workbenches and templates",
     "启动页右上角可切换语言。双击打开工程，选中后按 F2 或右键重命名。右键也可固定工程、导出配置和已保存的串口历史。顶部在波形工作台 INFINILOG 和 CAN 工作台 INFINICAN 间切换。页面加号紧跟最后一页，悬停页签显示关闭按钮。右侧的滑杆图标打开「工作区工具」，可冻结画面、清空数据、同步当前页的时间轴、全部跟随、导出缓冲 CSV，以及保存或载入通道和工作区模板。「布局预设」新建单图、双图或四宫格。「回放 CSV」可独立选通道、暂停、调速和跳转时间。",
     "Choose a language at startup. Double-click a project to open it, press F2 to rename it, or right-click to pin or export it with saved serial history. Switch between INFINILOG and INFINICAN at the top. Hover over a page to close it. The sliders button opens Workspace tools for Freeze, Clear and synchronization. This menu synchronizes the current tab, follows live in all plots, exports buffered CSV, and saves or loads templates. Layouts creates single, dual or four-plot pages. Replay CSV supports channel selection, pause, speed and seek."),
    ("plots", "波形、柱形与时间导航", "Plots, bars and time navigation",
     "左侧设置上方的文件夹用于切换工程。左键 AUTO 持续适配 Y，右键可选单次适配。点 + 新建工作区或图卡，双击工作区页签重命名。拖动图卡标题栏可交换位置。下方输入时间窗长度，拖动滑条回看历史。重新开启跟随会保留时间窗宽度。默认只画曲线。坐标使用普通十进制。在「通道」菜单分别勾选曲线和柱形，可同时显示曲线和视窗右端读数；上方为通道名，下方仍是时间。中线可设置柱形基准。从右侧拖入已启用的电机反馈或 CAN 解码信号。右键波形可添加计算通道、打开双游标统计、导出选区内的多源 CSV。未选择时导出可见范围。",
     "Use the folder above Settings to switch projects. Click AUTO to toggle Y tracking or right-click for a single fit. Use + for new workspaces and plots, double-click a tab to rename it, and drag plot titles to swap positions. Type a time span and drag the navigator to inspect history. Follow preserves span. The Channel menu selects lines and bars independently; bars show the right-edge sample; Baseline sets the bar origin. Drag motor feedback or decoded CAN signals from the right sidebar. Right-click a plot for math channels, cursor statistics or multi-source CSV. Export uses the selection or the visible range."),
    ("channels", "通道数据", "Channel data",
     "从右侧拖动通道名或数值到某张图，双击名称可编辑。点击小色块换色，在图卡「通道」中选择曲线或柱形。点击光标旁的箭头可选 X 轴全曲线。按住中键拖动读数，中键双击复位。「通道设置」可调背景不透明度、选择整组或单独拖动。窄窗口用顶栏侧栏图标打开右栏。清空采样会保留各图卡的通道选择。",
     "Drag a channel name or value into a plot, double-click to rename, click a swatch to recolor, and select lines or bars in Channels. Use the cursor arrow to select all curves on X. Drag readings with middle click, double middle-click to reset. Search Settings for opacity and drag mode. The sidebar icon opens the right panel. Clearing samples keeps selections."),
    ("markers", "标记与定位", "Markers and navigation",
     "默认 Ctrl+左键在波形中添加标记。左侧书签按钮可查看和删除标记，也可切换标记线或名称的显示。",
     "Ctrl+left-click marks a plot time. The left bookmark panel lists markers and controls marker lines and labels."),
    ("commands", "命令预设", "Command presets",
     "左侧命令页保存常用发送命令，可将预设载入终端或直接发送。命令可分组，支持文本、十六进制和行尾设置。",
     "Save and group frequent commands here, then load them into the terminal or send them directly. Presets support text, hex and line endings."),
    ("components", "组件与布局锁", "Components and layout lock",
     "双击组件或拖到图卡边缘分屏。点 ⋯ 绑定通道，拖动标题把手到另一张卡中央交换位置。页签旁的锁防止误改布局。按钮和滑条默认禁止发送，核对命令与设备后再启用。",
     "Double-click a component or drop it at an edge. Bind channels via ⋯. Drag titles to swap cards. Lock the layout beside the workspace tabs. Check the command and device before enabling output."),
    ("terminal", "串口终端与 CSV", "Serial terminal and CSV",
     "底部终端显示 RX、TX 和 AI TX，可切换文本或十六进制。点格式按钮向上设置行尾和正文转义。「历史」搜索并回填成功发送的内容，不会自动发送。录制 CSV 会逐帧写盘，结束录制后完成文件。历史恢复和缓冲导出适用于已经采到的数据。",
     "The terminal labels RX, TX and AI TX and supports text and hex. Open Format to set endings and escapes. History recalls successful sends without resending. CSV recording streams frames to disk and finalizes when stopped. Restore and export captured samples from history."),
    ("ai_settings", "AI 接口与授权", "AI interface and permissions",
     "在 AI 设置开启本机接口，勾选允许的操作，再复制一条接入命令。默认只读，授权可随时撤销。",
     "Start the local API from AI settings and copy a request example. Reading, control and preset sending have separate permissions."),
    ("ai", "AI 活动与结果", "AI activity and results",
     "底部 AI 活动可查看读取区间、命令参数、结果和分析摘要，也能复制 JSON。分析包含时间范围时，点「定位波形」查看对应区间并添加异常标记。",
     "AI activity shows read ranges, commands and analysis. Use Locate waveform to jump to a reported interval and mark anomalies."),
    ("can", "CAN 分析", "CAN analysis",
     "在 INFINICAN 刷新设备、选择适配器并开始分析。串口可同时接收。点击带箭头的列名组合筛选，漏斗表示已筛选，导出 CSV 可选当前筛选或全部缓存（最近 10 万帧）。总线统计包含最近 60 秒负载和按 ID 统计。数据解析页切换插件视图。点选帧暂停查看，后台继续接收。按 ID 统计页可加载 JSON 解码插件，双击返回对应报文。",
     "Refresh devices in INFINICAN, select the adapter and start capture. Serial capture continues. Filter via header arrows (funnel when active) and export filtered or buffered frames (last 100,000). Statistics includes bus load and ID summaries. Open Data views for plugin pages."),
    ("settings", "使用说明与重看引导", "Help and replaying this guide",
     "在左侧插件中选择主题。左下角设置可调整语言、刷新率、吸附和快捷键。点左下角「?」打开使用说明，再点窗口底部「重新体验新手引导」。端口不可用时检查占用，崩溃后可在程序目录找 infinilog_crash.log。",
     "Use Plugins for themes and Settings for language, refresh, snap and shortcuts. Help reopens this guide. Check port ownership if unavailable. Look for infinilog_crash.log beside the executable after a crash."),
)

SHORTCUTS = (
    ("marker", "标记最新采样", "Mark latest sample", "Ctrl+M"),
    ("auto_y", "自动 Y 轴", "Auto Y", "Alt+Y"),
    ("follow", "跟随最新", "Follow latest", "Alt+F"),
    ("snap", "吸附波形", "Snap to waveform", "Alt+S"),
    ("crosshair", "十字光标", "Crosshair", ""),
    ("readout", "数据读数", "Readings", ""),
    ("fit_btn", "仅适配一次 Y 轴", "Fit Y once", ""),
    ("pause_btn", "冻结或恢复画面", "Freeze or resume plots", ""),
    ("follow_all", "全部跟随最新", "Follow latest in all plots", ""),
)
MARKER_MODIFIERS = (
    ("Ctrl", QtCore.Qt.KeyboardModifier.ControlModifier),
    ("Shift", QtCore.Qt.KeyboardModifier.ShiftModifier),
    ("Alt", QtCore.Qt.KeyboardModifier.AltModifier),
    ("Disabled", None),
)


HELP_TOPICS = GUIDE + (
    ("layout","分屏、交换与撤销","Split, swap and undo",
     "将组件拖到图卡边缘，预览区域表示新卡的位置。拖动已有图卡左上角把手到另一张卡中央可交换位置，拖到边缘重新分屏。双击页签可改名，拖动页签可排序。锁只固定当前页布局，其他页仍可编辑。Ctrl+Z 撤销标记或当前页布局，Ctrl+Y 重做。锁定页仍可撤销标记。恢复默认布局会跳过锁定页。",
     "Drop at an edge to split or drag a title to the center to swap. Double-click tabs to rename and drag to reorder. Ctrl+Z undoes marker or layout edits. Ctrl+Y redoes them. Locking protects layouts only. Reset skips locked pages."),
    ("imu","姿态与加速度","Attitude and acceleration",
     "点击组件右上角三个点绑定输入，按通道序号匹配。姿态可选 wxyz、xyzw、欧拉角或六轴融合。欧拉角依次为横滚、俯仰、航向。融合依次绑定 Ax、Ay、Az、Gx、Gy、Gz，角速率单位要与设备一致。六轴航向会漂移。加速度去重力需要额外的 wxyz 四元数，已去重力的数据请关闭该选项。左键旋转、中键平移、滚轮缩放、双击恢复取景。姿态归零只改变显示参考系。勾选「二维 XY 方向及轨迹」查看投影方向及最近 60 次更新的端点轨迹，并非位置轨迹。",
     "Use the three dots to bind by channel index. Select wxyz, xyzw, roll/pitch/yaw or fusion with Ax Ay Az Gx Gy Gz. Check gyro units. Yaw may drift. Gravity removal requires wxyz and raw acceleration. Left drag rotates, middle drag pans, wheel zooms and double-click resets the camera. Zero changes the reference orientation."),
    ("control","按钮与滑条发送","Button and slider output",
     "先配置命令和行尾，检查目标设备后勾选启用控制。按钮支持单击、按住或切换，后两种需填写松开或关闭命令。滑条例子 SET {value} 会插入目标数值。频率为 0 时松手发送，连续发送上限为 20 Hz。已发送仅表示串口写入成功，实际状态请查看反馈通道。切页、失焦或重连后请重新核对授权。断线时松开命令可能无法送达。",
     "Check command, line ending and device before enabling output. Hold and toggle require a release/off command. SET {value} inserts the slider value. Zero Hz sends on release, continuous rate is limited to 20 Hz. A write does not confirm device state. Check feedback and rearm after focus or connection changes."),
    ("files","录制、回放与历史","Recording, replay and history",
     "需要完整数据时，开始采集后立即录制 CSV，停止录制后等待文件写完。未录制时可从工作区工具的 CSV 数据中导出当前缓冲，已被覆盖的帧无法导出。回放文件首列为 time_s，按时间递增排列。打开回放前先在工作区配置显示组件，回放时可选只读副本，通道列序应与绑定一致。冻结画面仍会采集，断开连接可结束采集。",
     "Record CSV for complete sessions. Export buffered CSV only includes retained samples. Replay expects time_s first in timestamp order. Configure a display card before replay and match its channel order. Freezing keeps capture running. Disconnect ends capture."),
    ("updates","更新、备份与回退","Updates and backups",
     "点击左上角工程名旁的版本号检查更新，右键或长按打开版本菜单。设置下载源可选自动、GitHub 或 Gitee。手动选源只查询对应平台。自动模式并行查询两个平台，优先选择可校验的最新版本，同版本摘要冲突时停止。离线时可从打开下载源进入发行页，核对可信摘要后把 ZIP 和同名 .sha256 放在一起，从本地 ZIP 更新。仅接受更高版本。更新前停止录制并导出完整配置。旧版回退可恢复配置旁的 .v2.bak 或 .v1.bak，1.3 波形模板不含组件和布局比例。",
     "Click the version next to the project name to check for updates. Right-click or hold to choose Auto, GitHub or Gitee. Manual sources work independently. Auto chooses the newest available version and stops on conflicting checksums for the same version. For offline updates verify the ZIP and keep its .sha256 alongside it. Only newer versions are accepted. Finish recording and export settings first. Restore .v2.bak or .v1.bak for rollback. Legacy plot templates omit components and split ratios."),
)


class HelpDialog(QtWidgets.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("INFINILOG 使用说明"))
        self.resize(880, 620)
        layout = QtWidgets.QVBoxLayout(self)
        body = QtWidgets.QHBoxLayout()
        topics = QtWidgets.QListWidget()
        topics.setMaximumWidth(235)
        browser = QtWidgets.QTextBrowser()
        body.addWidget(topics)
        body.addWidget(browser, 1)
        layout.addLayout(body, 1)
        for _, zh, en, _, _ in HELP_TOPICS:
            topics.addItem(tr(zh, en))

        def show_topic(index):
            if index < 0:
                return
            _, zh, en, body_zh, body_en = HELP_TOPICS[index]
            import html
            lines = [html.escape(line.strip()) for line in re.split(r"(?<=[。！？])|(?<=[.?!])\s+", tr(body_zh, body_en)) if line.strip()]
            lines[0] = f"<strong>{lines[0]}</strong>"
            browser.setHtml(f"<h1 style='color:#779fdf'>{html.escape(tr(zh, en))}</h1><ul>" +
                            "".join(f"<li style='margin-bottom:12px'>{line}</li>" for line in lines) + "</ul>")

        topics.currentRowChanged.connect(show_topic)
        topics.setCurrentRow(0)
        buttons = QtWidgets.QHBoxLayout()
        replay = QtWidgets.QPushButton(tr("重新体验新手引导", "Replay getting started"))
        replay.clicked.connect(self._replay)
        buttons.addWidget(replay)
        buttons.addStretch()
        close = QtWidgets.QPushButton(tr("关闭", "Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _replay(self):
        self.accept()
        QtCore.QTimer.singleShot(0, self.parent()._show_tutorial)


class WorkbenchGuide(QtWidgets.QWidget):
    completed = QtCore.Signal(bool)

    def __init__(self, main):
        super().__init__(main.centralWidget())
        self.main = main
        self.step = 0
        self.target = None
        self.old_state = (main.workbench_tabs.currentIndex(), main.sidebar.currentIndex(),
                          main.bottom_tabs.currentIndex(), main.channel_panel_override)
        self.card = QtWidgets.QFrame(self)
        self.card.setObjectName("guideCard")
        accent, surface, _, _ = SKINS[main.theme]
        light = QtGui.QColor(surface).lightness() > 150
        ink = "#23354b" if light else "#e3ebf8"
        background = "#ffffff" if light else "#202b3b"
        self.card.setStyleSheet(
            f"QFrame#guideCard {{ background:{background}; border:1px solid {accent}; border-radius:10px; }}"
            f"QLabel, QTextBrowser, QCheckBox {{ border:0; background:transparent; color:{ink}; }}"
            f"QPushButton#guideNext {{ background:{accent}; color:{'#ffffff' if light else '#101722'}; }}"
        )
        layout = QtWidgets.QVBoxLayout(self.card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.heading = QtWidgets.QLabel()
        self.heading.setStyleSheet(f"color:{accent};font-size:{12 * main.ui_zoom / 100:g}pt;font-weight:600")
        self.heading.setWordWrap(True)
        self.progress = QtWidgets.QProgressBar()
        self.guide = tuple(g for g in GUIDE if g[0] != "can" or main.can_panel.mounted)
        self.progress.setRange(0, len(self.guide))
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setStyleSheet(f"QProgressBar {{background:{surface};border:0}} QProgressBar::chunk {{background:{accent}}}")
        self.body = QtWidgets.QTextBrowser()
        self.body.document().setDocumentMargin(0)
        self.body.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.body.setMinimumHeight(1)
        self.body.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.heading)
        layout.addWidget(self.progress)
        layout.addWidget(self.body)
        buttons = QtWidgets.QGridLayout()
        self.no_repeat = QtWidgets.QCheckBox(tr("不再自动显示", "Do not show automatically"))
        buttons.addWidget(self.no_repeat, 0, 0, 1, 3)
        self.back = QtWidgets.QPushButton(tr("上一步", "Back"))
        self.back.clicked.connect(lambda: self._move(-1))
        buttons.addWidget(self.back, 1, 0)
        skip = QtWidgets.QPushButton(tr("跳过", "Skip"))
        skip.clicked.connect(lambda: self._finish(self.no_repeat.isChecked()))
        buttons.addWidget(skip, 1, 1)
        self.next_button = QtWidgets.QPushButton()
        self.next_button.setObjectName("guideNext")
        self.next_button.clicked.connect(lambda: self._move(1))
        buttons.addWidget(self.next_button, 1, 2)
        layout.addLayout(buttons)
        self.parent().installEventFilter(self)
        self._render()
        self.show()
        self.raise_()
        self.next_button.setFocus()

    def _finish(self, remember):
        m = self.main
        self.parent().removeEventFilter(self)
        workbench, sidebar, bottom, override = self.old_state
        m.workbench_tabs.setCurrentIndex(workbench)
        m.sidebar.setCurrentIndex(sidebar)
        m.sidebar_actions.button(sidebar).setChecked(True)
        m.bottom_tabs.setCurrentIndex(bottom)
        m.channel_panel_override = override
        m._update_channel_sidebar()
        self.hide()
        self.completed.emit(remember)
        self.deleteLater()

    def _move(self, delta):
        if self.step + delta == len(self.guide):
            self._finish(True)
        elif self.step + delta >= 0:
            self.step += delta
            self._render()

    def _render(self):
        region, title, en_title, zh, en = self.guide[self.step]
        m = self.main
        # Preview the CAN page without activating a device scan.
        with QtCore.QSignalBlocker(m.workbench_tabs):
            m.workbench_tabs.setCurrentIndex(int(region == "can"))
        m.center_pages.setCurrentIndex(int(region == "can"))
        m.channel_panel_override = True if region == "channels" else self.old_state[3]
        m._update_channel_sidebar()
        sidebar_steps = {"connection": 0, "commands": 1, "markers": 2, "ai_settings": 3, "ai": 3, "components": 4}
        if region in sidebar_steps:
            m.sidebar.setCurrentIndex(sidebar_steps[region])
            m.sidebar_actions.button(sidebar_steps[region]).setChecked(True)
        m.bottom_tabs.setCurrentIndex(int(region == "ai"))
        self.target = {
            "connection": m.left_scroll, "navigation": m.workbench_tabs, "plots": m.workspace_tabs,
            "channels": m.right_sidebar, "markers": m.sidebar, "commands": m.sidebar,
            "ai_settings": m.sidebar, "terminal": m.bottom_tabs,
            "components": m.sidebar, "ai": m.bottom_tabs, "can": m.can_panel, "settings": m.help_btn,
        }[region]
        self.card.setAccessibleName(tr(title, en_title))
        self.heading.setText(f"{self.step + 1}/{len(self.guide)}  {tr(title, en_title)}")
        self.progress.setValue(self.step + 1)
        self.body.setPlainText(tr(zh, en))
        self.body.verticalScrollBar().setValue(0)
        self.back.setEnabled(self.step > 0)
        self.next_button.setText(tr("完成", "Finish") if self.step + 1 == len(self.guide) else tr("下一步", "Next"))
        QtCore.QTimer.singleShot(0, self, self._reposition)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Resize:
            self._reposition()
        return False

    def _highlight(self):
        if self.target is None:
            return QtCore.QRect()
        return QtCore.QRect(self.mapFromGlobal(self.target.mapToGlobal(QtCore.QPoint())),
                            self.target.size()).adjusted(-3, -3, 3, 3).intersected(self.rect())

    def _reposition(self):
        self.setGeometry(self.parent().rect())
        area = self.rect().adjusted(8, 8, -8, -8)
        layout = self.card.layout()
        width = min(max(1, area.width()), 420)
        self.card.setFixedWidth(width)
        text_width = max(1, width - layout.contentsMargins().left() - layout.contentsMargins().right()
                         - 2 * self.card.frameWidth())
        # Measure without a scrollbar so a long previous step cannot affect wrapping.
        document = self.body.document().clone()
        document.setTextWidth(text_width)
        desired = math.ceil(document.size().height()) + 3
        self.heading.setFixedHeight(self.heading.heightForWidth(text_width))
        chrome = layout.minimumSize().height() - self.body.minimumHeight() + 2 * self.card.frameWidth()
        height = min(max(1, area.height()), chrome + desired)
        self.card.setFixedHeight(height)
        layout.activate()
        target = self._highlight()
        candidates = ((target.right() + 12, target.top()), (target.left() - width - 12, target.top()),
                      (target.left(), target.bottom() + 12), (target.left(), target.top() - height - 12),
                      (area.right() - width, area.bottom() - height))

        def placement(point):
            x, y = point
            x = max(area.left(), min(x, area.right() - width + 1))
            y = max(area.top(), min(y, area.bottom() - height + 1))
            overlap = QtCore.QRect(x, y, width, height).intersected(target)
            return overlap.width() * overlap.height(), QtCore.QPoint(x, y)

        _, position = min(map(placement, candidates), key=lambda candidate: candidate[0])
        self.card.move(position)
        self.update()

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        highlight = QtCore.QRectF(self._highlight())
        mask = QtGui.QPainterPath()
        mask.addRect(QtCore.QRectF(self.rect()))
        mask.addRoundedRect(highlight, 6, 6)
        painter.fillPath(mask, QtGui.QColor(12, 24, 42, 155))
        painter.setPen(QtGui.QPen(QtGui.QColor(SKINS[self.main.theme][0]), 2))
        painter.drawRoundedRect(highlight, 6, 6)
        card = QtCore.QRectF(self.card.geometry())
        if not highlight.isEmpty() and not card.intersects(highlight):
            center = highlight.center()
            x = min(card.right() - 16, max(card.left() + 16, center.x()))
            y = min(card.bottom() - 16, max(card.top() + 16, center.y()))
            if highlight.right() < card.left():
                origin, angle = QtCore.QPointF(card.left(), y), 180
            elif highlight.left() > card.right():
                origin, angle = QtCore.QPointF(card.right(), y), 0
            elif highlight.bottom() < card.top():
                origin, angle = QtCore.QPointF(x, card.top()), -90
            else:
                origin, angle = QtCore.QPointF(x, card.bottom()), 90
            painter.translate(origin)
            painter.rotate(angle)
            painter.setBrush(painter.pen().color())
            painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(0, -5), QtCore.QPointF(8, 0), QtCore.QPointF(0, 5)]))


class SettingsDialog(QtWidgets.QDialog):
    def open_projects(self):
        self.reject()
        QtCore.QTimer.singleShot(0, self.main, self.main._choose_project)

    def __init__(self, main, parent=None, section_name=""):
        super().__init__(parent or main)
        self.main = main
        self.setWindowTitle(tr("通用设置"))
        self.resize(700, 510)

        lay = QtWidgets.QVBoxLayout(self)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(tr("搜索设置，例如：读数、吸附、刷新频率", "Search settings, e.g. readings, snap, refresh"))
        self.search.setClearButtonEnabled(True)
        lay.addWidget(self.search)
        body = QtWidgets.QHBoxLayout()
        nav = QtWidgets.QListWidget()
        nav.setMaximumWidth(155)
        pages = QtWidgets.QStackedWidget()
        nav.currentRowChanged.connect(pages.setCurrentIndex)
        body.addWidget(nav)
        body.addWidget(pages, 1)
        lay.addLayout(body, 1)

        def section(title):
            nav.addItem(title)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            page = QtWidgets.QWidget()
            scroll.setWidget(page)
            pages.addWidget(scroll)
            return QtWidgets.QFormLayout(page)

        form = section(tr("界面"))
        from app.ui.dock_layout import choices
        self.docking = QtWidgets.QComboBox()
        self.docking.addItems(choices())
        self.docking.setCurrentIndex(main.dock_mode)
        form.addRow(tr("终端布局", "Terminal layout"), self.docking)
        self.projects = QtWidgets.QPushButton(tr("打开或新建工程…", "Open or create project…"))
        self.projects.setToolTip(tr("关闭设置并选择工程，未应用的修改将取消", "Discard unapplied changes and choose a project"))
        self.projects.clicked.connect(self.open_projects)
        form.addRow(tr("工程", "Projects"), self.projects)
        self.language_combo = QtWidgets.QComboBox()
        self.language_combo.addItem("简体中文", "zh")
        self.language_combo.addItem("English", "en")
        self.language_combo.setCurrentIndex(self.language_combo.findData(main.language))
        form.addRow(tr("语言（重启生效）"), self.language_combo)
        from app.plugins.extension_panel import skin_info
        self.theme_combo = QtWidgets.QComboBox()
        for key, colors in main.skins.items():
            title, description = skin_info(key)
            tile = QtGui.QPixmap(18, 18)
            tile.fill(QtGui.QColor(colors[0]))
            self.theme_combo.addItem(QtGui.QIcon(tile), title, key)
            self.theme_combo.setItemData(self.theme_combo.count()-1, description, QtCore.Qt.ItemDataRole.ToolTipRole)
        self.theme_combo.setCurrentIndex(self.theme_combo.findData(main.theme))
        form.addRow(tr("主题", "Theme"), self.theme_combo)
        self.theme_combo.currentIndexChanged.connect(lambda: main._apply_style(self.theme_combo.currentData()))
        self.rejected.connect(lambda: main._apply_style())
        self.update_source = QtWidgets.QComboBox()
        for key, label in (("auto",tr("自动","Auto")),("github","GitHub"),("gitee","Gitee")):
            self.update_source.addItem(label,key)
        self.update_source.setCurrentIndex(self.update_source.findData(main.update_source))
        form.addRow(tr("更新下载源","Update download source"),self.update_source)
        self.keep_version = QtWidgets.QCheckBox(tr("更新时保留当前版本供回退", "Keep current version for rollback"))
        self.keep_version.setChecked(main.keep_version)
        form.addRow(self.keep_version)
        if _FROZEN and sys.platform == "win32":
            for version, folder in retained_versions(_HERE):
                restore = QtWidgets.QPushButton(tr("回退到 ", "Restore ") + version)
                restore.clicked.connect(lambda _, path=folder: self._rollback(path))
                form.addRow(restore)
        self.system_caption = QtWidgets.QCheckBox()
        self.system_caption.setChecked(not main.integrated)
        form.addRow(tr("系统标题栏（重启生效）","System title bar (restart)"),self.system_caption)
        self.zoom_spin = QtWidgets.QSpinBox()
        self.zoom_spin.setRange(85, 140)
        self.zoom_spin.setSuffix(" %")
        self.zoom_spin.setValue(main.ui_zoom)
        form.addRow(tr("文字缩放"), self.zoom_spin)
        self.refresh_spin = RefreshChoice(main.refresh_rate)
        form.addRow(tr("刷新频率"), self.refresh_spin)

        form = section(tr("波形"))
        self.window_spin = QtWidgets.QDoubleSpinBox()
        self.window_spin.setRange(1, 60)
        self.window_spin.setDecimals(0)
        self.window_spin.setSuffix(" s")
        self.window_spin.setValue(float(main.window_spin.value()))
        form.addRow(tr("时间窗"), self.window_spin)

        self.history_spin = QtWidgets.QDoubleSpinBox()
        self.history_spin.setRange(10, 600)
        self.history_spin.setDecimals(0)
        self.history_spin.setSuffix(" s")
        self.history_spin.setValue(float(main.history_spin.value()))
        form.addRow(tr("历史缓冲"), self.history_spin)

        waveform_form = form
        form = section(tr("通道设置", "Channel settings"))
        channel_page = nav.count()-1
        self.stack_sources = QtWidgets.QCheckBox(tr("上下分区显示通道和 CAN 数据", "Stack channels and CAN data vertically"))
        self.stack_sources.setChecked(main.stack_sources)
        form.addRow(tr("右栏布局","Data sidebar"),self.stack_sources)
        self.restore_hidden = QtWidgets.QCheckBox(tr("恢复旧工程中全局隐藏的通道", "Restore globally hidden channels from older projects"))
        self.restore_hidden.setEnabled(not all(main.channel_visible))
        form.addRow(tr("通道可见性", "Channel visibility"), self.restore_hidden)
        self.line_width = QtWidgets.QDoubleSpinBox()
        self.line_width.setRange(0, 4)
        self.line_width.setSingleStep(.5)
        self.line_width.setSpecialValueText(tr("自动", "Auto"))
        self.line_width.setSuffix(" px")
        self.line_width.setValue(main.line_width)
        self.line_width.setToolTip(tr("自动线宽随屏幕缩放和曲线密度调整。手动值按物理像素设置。", "Auto adjusts to screen scale and curve density. Manual widths are in physical pixels."))
        form.addRow(tr("曲线宽度", "Line width"), self.line_width)
        self.opacity = QtWidgets.QSpinBox()
        self.opacity.setRange(0,100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(main.readout_opacity)
        form.addRow(tr("读数背景不透明度", "Reading background opacity"), self.opacity)
        self.separate = QtWidgets.QComboBox()
        self.separate.addItems([tr("整组移动", "Move together"), tr("单独移动", "Move separately")])
        self.separate.setCurrentIndex(int(main.separate_readings))
        form.addRow(tr("读数拖动", "Move readings"), self.separate)
        hint = QtWidgets.QLabel(tr("按住中键拖动读数，中键双击复位。", "Drag readings with middle mouse. Double middle-click to reset."))
        hint.setWordWrap(True)
        form.addRow(hint)
        self.snap_cb = QtWidgets.QCheckBox(tr("吸附波形"))
        self.snap_cb.setChecked(bool(main.snap_enabled))
        form.addRow(tr("吸附"), self.snap_cb)

        self.snap_spin = QtWidgets.QSpinBox()
        self.snap_spin.setRange(4, 60)
        self.snap_spin.setSuffix(" px")
        self.snap_spin.setValue(int(main.snap_px))
        form.addRow(tr("吸附范围"), self.snap_spin)

        self.snap_mode_combo = QtWidgets.QComboBox()
        self.snap_mode_combo.addItem(tr("吸附最近一点"), "point")
        self.snap_mode_combo.addItem(tr("X 轴全曲线读数"), "all")
        si = self.snap_mode_combo.findData(main.snap_mode)
        self.snap_mode_combo.setCurrentIndex(max(0, si))
        form.addRow(tr("吸附模式"), self.snap_mode_combo)

        self.near_cb = QtWidgets.QCheckBox(tr("标签显示在吸附点旁边"))
        self.near_cb.setChecked(bool(main.snap_near_point))
        form.addRow(tr("吸附标签"), self.near_cb)

        self.cursor_requested = False
        def request_cursor(*_):
            self.cursor_requested = True
            self.snap_cb.setChecked(True)
        self.snap_mode_combo.activated.connect(request_cursor)
        self.snap_mode_combo.currentIndexChanged.connect(lambda *_: self.snap_spin.setEnabled(self.snap_mode_combo.currentIndex()==0))
        self.snap_spin.setEnabled(self.snap_mode_combo.currentIndex()==0)
        form = waveform_form
        self.markers_cb = QtWidgets.QCheckBox(tr("显示标记"))
        self.markers_cb.setChecked(bool(main.show_markers))
        form.addRow(tr("标记"), self.markers_cb)

        self.labels_cb = QtWidgets.QCheckBox(tr("显示标记名称"))
        self.labels_cb.setChecked(bool(main.show_marker_labels))
        form.addRow(tr("标记名称"), self.labels_cb)

        self.raw_ts_cb = QtWidgets.QCheckBox(tr("原始数据时间戳"))
        self.raw_ts_cb.setChecked(bool(main.raw_ts.isChecked()))
        form.addRow(tr("时间戳"), self.raw_ts_cb)
        self.remember_sent = QtWidgets.QCheckBox(tr("保存本工程最近 200 条手动发送记录", "Remember 200 manual sends per project"))
        self.remember_sent.setChecked(main.send_history.enabled)
        form.addRow(tr("发送历史", "Send history"), self.remember_sent)

        self.zoom_unfollow_cb = QtWidgets.QCheckBox(tr("缩放 X 轴时取消“跟随最新”"))
        self.zoom_unfollow_cb.setChecked(bool(main.auto_unfollow_zoom))
        form.addRow(tr("缩放联动"), self.zoom_unfollow_cb)

        self.drag_unfollow_cb = QtWidgets.QCheckBox(tr("拖动时取消“跟随最新”"))
        self.drag_unfollow_cb.setChecked(bool(main.auto_unfollow_drag))
        form.addRow(tr("拖动联动"), self.drag_unfollow_cb)

        form = section(tr("采集"))
        self.history_enabled_cb = QtWidgets.QCheckBox(tr("关闭时保存、启动时加载历史"))
        self.history_enabled_cb.setChecked(bool(main.save_history_enabled))
        form.addRow(tr("历史持久化"), self.history_enabled_cb)

        self.reset_sizes_btn = QtWidgets.QPushButton(tr("重置所有窗口大小"))
        self.reset_sizes_btn.clicked.connect(main._reset_all_window_sizes)
        form.addRow(tr("窗口大小"), self.reset_sizes_btn)

        form = section(tr("CAN 分析", "CAN analysis"))
        form.addRow(QtWidgets.QLabel(tr("运行库由 INFINICAN 自动检测，可在该页一键安装。",
                                       "INFINICAN detects its runtime and can install it from that page.")))
        self.can_override = QtWidgets.QCheckBox(tr("覆盖适配器速率", "Override adapter bit rates"))
        self.can_override.setChecked(main.can_panel.rate_override is not None)
        form.addRow(self.can_override)
        self.can_rates = []
        for label, value in zip((tr("仲裁速率", "Nominal bitrate"), tr("数据速率", "Data bitrate")),
                                main.can_panel.rate_override or (1000000, 5000000)):
            rate = QtWidgets.QSpinBox()
            rate.setRange(10000, 8000000)
            rate.setValue(value)
            rate.setSuffix(" bit/s")
            rate.setEnabled(self.can_override.isChecked())
            self.can_override.toggled.connect(rate.setEnabled)
            self.can_rates.append(rate)
            form.addRow(label, rate)
        can_page = nav.count() - 1
        form = section(tr("快捷键", "Shortcuts"))
        self.shortcut_fields = {}
        for key, label, english, default in SHORTCUTS:
            field = QtWidgets.QKeySequenceEdit(QtGui.QKeySequence(main.shortcut_keys.get(key, default)))
            field.setMaximumSequenceLength(1)
            self.shortcut_fields[key] = field
            form.addRow(tr(label, english), field)
        self.marker_modifier = QtWidgets.QComboBox()
        for name, modifier in MARKER_MODIFIERS:
            self.marker_modifier.addItem(tr("禁用", "Disabled") if modifier is None else name + tr("+左键", "+left click"), name)
        self.marker_modifier.setCurrentIndex(max(0, self.marker_modifier.findData(main.marker_modifier)))
        form.addRow(tr("点击波形添加标记", "Mark time with mouse"), self.marker_modifier)
        self.nav = nav
        nav.setCurrentRow({"can":can_page, "channels":channel_page}.get(section_name, 0))
        empty = QtWidgets.QLabel(tr("没有匹配的设置", "No matching settings"))
        body.addWidget(empty)
        empty.hide()
        def search_settings(text):
            query = text.strip().casefold()
            matches = []
            for i in range(nav.count()):
                layout = pages.widget(i).widget().layout()
                entire = query in nav.item(i).text().casefold()
                found = entire
                for j in range(layout.rowCount()):
                    fields = [layout.itemAt(j, role) for role in QtWidgets.QFormLayout.ItemRole]
                    labels = [item.widget().text() for item in fields if item and
                              isinstance(item.widget(), (QtWidgets.QLabel, QtWidgets.QAbstractButton))]
                    show = entire or any(query in label.casefold() for label in labels)
                    layout.setRowVisible(j, show)
                    found |= show
                nav.item(i).setHidden(not found)
                if found:
                    matches.append(i)
            empty.setVisible(not matches)
            pages.setVisible(bool(matches))
            if matches and nav.currentRow() not in matches:
                nav.setCurrentRow(matches[0])
        self.search.textChanged.connect(search_settings)
        QtGui.QShortcut(QtGui.QKeySequence.StandardKey.Find, self, activated=self.search.setFocus)

        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        apply_btn = QtWidgets.QPushButton(tr("应用"))
        apply_btn.setObjectName("primary")
        apply_btn.clicked.connect(self._apply)
        cancel_btn = QtWidgets.QPushButton(tr("取消"))
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(apply_btn)
        row.addWidget(cancel_btn)
        lay.addLayout(row)

    def _rollback(self, folder):
        self.reject()
        self.main._run_update_task(lambda: prepare_rollback(_HERE, folder),
                                   lambda update: self.main._install_update(update, rollback=True),
                                   tr("正在准备回退…", "Preparing rollback…"))

    def _apply(self) -> None:
        m = self.main
        keys = {key: field.keySequence().toString(QtGui.QKeySequence.SequenceFormat.PortableText)
                for key, field in self.shortcut_fields.items()}
        assigned = [key for key in keys.values() if key]
        if len(assigned) != len(set(assigned)) or "Ctrl+Return" in assigned:
            QtWidgets.QMessageBox.warning(self, tr("快捷键", "Shortcuts"),
                                          tr("快捷键不能重复或占用 Ctrl+Return。", "Use unique shortcuts and leave Ctrl+Return available."))
            return
        m.shortcut_keys = keys
        m.marker_modifier = self.marker_modifier.currentData()
        m._install_shortcuts()

        can_rates = tuple(rate.value() for rate in self.can_rates) if self.can_override.isChecked() else None
        if can_rates != m.can_panel.rate_override:
            m.can_panel.stop()
            m.can_panel.rate_override = can_rates
            m.can_panel.discover()

        m.language = self.language_combo.currentData()
        m.keep_version = self.keep_version.isChecked()
        m._select_source(self.update_source.currentData())
        m.qsettings.setValue("integrated", not self.system_caption.isChecked())
        if self.docking.currentIndex() != m.dock_mode:
            from app.ui.dock_layout import arrange
            arrange(m, self.docking.currentIndex())
        m.ui_zoom = self.zoom_spin.value()
        m.refresh_rate = self.refresh_spin.value()
        m.timer.set_rate(m.refresh_rate)
        m.select_skin(self.theme_combo.currentData())
        m.extension_panel.refresh()
        m.window_spin.setValue(float(self.window_spin.value()))
        m.history_spin.setValue(float(self.history_spin.value()))
        m.save_history_enabled = bool(self.history_enabled_cb.isChecked())
        m.stack_sources = self.stack_sources.isChecked()
        m._place_sources()
        if self.restore_hidden.isChecked():
            for i, visible in enumerate(m.channel_visible):
                if not visible:
                    m._on_visibility(i, True)
            m._rebuild_channel_rows(m.channel_count)
        m.line_width = self.line_width.value()
        m.readout_opacity = self.opacity.value()
        m.separate_readings = bool(self.separate.currentIndex())
        for panel in m._all_panels():
            m._style_readings(panel)
        activate = self.snap_cb.isChecked() and (self.cursor_requested or not m.snap_enabled or m.snap_mode != self.snap_mode_combo.currentData())
        m.snap_near_point = bool(self.near_cb.isChecked())
        m.snap_mode = str(self.snap_mode_combo.currentData() or "point")
        if hasattr(m, "snap_mode_combo"):
            mi = m.snap_mode_combo.findData(m.snap_mode)
            m.snap_mode_combo.setCurrentIndex(max(0, mi))
        m.auto_unfollow_zoom = bool(self.zoom_unfollow_cb.isChecked())
        m.auto_unfollow_drag = bool(self.drag_unfollow_cb.isChecked())
        m.snap_cb.setChecked(bool(self.snap_cb.isChecked()))
        m.snap_spin.setValue(int(self.snap_spin.value()))
        m.show_markers_cb.setChecked(bool(self.markers_cb.isChecked()))
        m.show_marker_labels_cb.setChecked(bool(self.labels_cb.isChecked()))
        m.raw_ts.setChecked(bool(self.raw_ts_cb.isChecked()))
        m.send_history.enabled = self.remember_sent.isChecked()
        m._on_snap_changed()
        if activate:
            m._activate_cursor_mode()
        m._refresh_markers()
        m._schedule_save()
        self.accept()


# Accent, workbench, card edge and plot background.
SKINS = {
    "studio": ("#779FDF", "#111925", "#30415a", "#0e151f"),
    "graphite": ("#8cb9ef", "#202328", "#393f48", "#16191d"),
    "jade": ("#64c9b5", "#101d20", "#284743", "#0c171a"),
    "iris": ("#b29bf5", "#191725", "#403857", "#14121e"),
    "daylight": ("#315fa4", "#ebf1f8", "#c4d2e4", "#ffffff"),
    "classic": ("#779FDF", "#10151c", "#243042", "#0b1016"),
}


def load_skins(folder):
    for path in Path(folder).glob("*.json"):
        try:
            if path.stat().st_size > 8192:
                continue
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            colors = tuple(data[key] for key in ("accent", "surface", "edge", "plot"))
            if all(isinstance(c, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", c) for c in colors):
                SKINS["user-" + path.stem] = colors
        except (OSError, ValueError, TypeError, KeyError):
            continue


SKIN_FOLDER = Path(_HERE) / "skins"
load_skins(SKIN_FOLDER)


class UpdateTask(QtCore.QThread):
    progress = QtCore.Signal(int)
    phase = QtCore.Signal(str, int)
    completed = QtCore.Signal(object, object)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            result = self.operation()
        except Exception as exc:
            self.completed.emit(None, str(exc))
        else:
            self.completed.emit(result, None)


def message_panel(parent, title, heading, body="", confirm=None, details=""):
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(min(480, parent.screen().availableGeometry().width() - 32))
    layout = QtWidgets.QVBoxLayout(dialog)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(14)
    for text in (heading, body):
        if not text:
            continue
        label = QtWidgets.QLabel()
        label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setText(text)
        if text == heading:
            font = parent.font()
            font.setBold(True)
            label.setFont(font)
        layout.addWidget(label)
    if details:
        notes = QtWidgets.QPlainTextEdit()
        notes.setReadOnly(True)
        notes.setPlainText(details)
        notes.setMaximumHeight(180)
        layout.addWidget(notes)
    row = QtWidgets.QHBoxLayout()
    row.addStretch()
    if confirm:
        cancel = QtWidgets.QPushButton(tr("取消", "Cancel"))
        cancel.setDefault(True)
        cancel.clicked.connect(dialog.reject)
        row.addWidget(cancel)
    ok = QtWidgets.QPushButton(confirm or tr("知道了", "OK"))
    ok.setObjectName("primary")
    ok.setMinimumWidth(100)
    ok.clicked.connect(dialog.accept)
    row.addWidget(ok)
    layout.addLayout(row)
    dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
    return dialog


class MainWindow(WindowChrome, LayoutMixin, QtWidgets.QMainWindow):
    recovered = QtCore.Signal(str)

    def __init__(self, config_path: str = "", parent=None):
        super().__init__(parent)
        if os.path.isfile(ICON_PATH):
            try:
                self.setWindowIcon(QtGui.QIcon(ICON_PATH))
            except Exception:
                pass
        self.resize(1500, 920)
        self.setMinimumSize(420, 360)
        self.csv_job: Optional[CsvExport] = None
        self.read_api: Optional[SampleReadServer] = None
        self.plot_snapshots = {}

        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_AlwaysShowToolTips)
        self.config_path = config_path or CONFIG_PATH
        if os.path.abspath(self.config_path) == os.path.abspath(CONFIG_PATH):
            self.history_path = HISTORY_PATH
        else:
            stem = os.path.splitext(os.path.basename(self.config_path))[0]
            old_path = os.path.join(_HERE, f"{stem}_history.npz")
            adjacent = str(Path(self.config_path).with_name(f"{stem}_history.npz"))
            self.history_path = next((base for base in ((adjacent,) if stem == "project" else (adjacent,old_path))
                                      if any(os.path.isfile(base + suffix) for suffix in ("",".recovery.npz",".bak.npz"))),adjacent)
        self._config_error = ""
        self._config_source_version = SCHEMA_VERSION
        try:
            self.cfg, self._config_source_version = read_settings(self.config_path)
        except FileNotFoundError:
            self.cfg = {}
        except (OSError, ValueError) as exc:
            self.cfg = {}
            self._config_error = str(exc)
        self._backup_recovered = False
        if self._config_error:
            try:
                self.cfg, self._config_source_version = read_settings(str(self.config_path)+".bak")
                self._backup_recovered = True
                self._config_error = ""
            except (ValueError,OSError):
                pass
        raw_shortcuts = self.cfg.get("shortcuts", {})
        self.shortcut_keys = {key: value for key, value in raw_shortcuts.items() if isinstance(value, str)} if isinstance(raw_shortcuts, dict) else {}
        self.marker_modifier = self.cfg.get("marker_modifier", "Ctrl")
        self.tutorial_seen = bool(self.cfg.get("tutorial_seen", False))
        self._shortcuts = []

        self.language = "en" if self.cfg.get("language") == "en" else "zh"
        app = QtWidgets.QApplication.instance()
        override = getattr(app,"project_language",None)
        if override and override[0] == str(self.config_path):
            self.language = override[1]
            app.project_language = None
        set_language(self.language)
        from app.ui.dialogs import install
        install(QtWidgets.QApplication.instance(), ICON_PATH)
        self.setWindowTitle(tr("INFINILOG — 高性能串口示波器"))
        self.ui_zoom = self.cfg.get("ui_zoom", 100)
        if not isinstance(self.ui_zoom, int) or not 85 <= self.ui_zoom <= 140:
            self.ui_zoom = 100
        self.refresh_rate = display_rate(self.cfg.get("refresh_rate"))
        from app.plugins.extension_store import Store
        self.extensions = Store(Path(self.config_path).parent / ".extensions")
        self.skins = SKINS
        self.extension_themes = {}
        self.load_extension_themes()
        from app.plugins.component_registry import ComponentRegistry
        self.components = ComponentRegistry(self.extensions, self.cfg)
        self.theme = self.cfg.get("theme", "studio")
        if self.theme not in SKINS:
            self.theme = "studio"

        cfg_count = 1
        try:
            cfg_count = int(self.cfg.get("channel_count", 1))
        except (TypeError, ValueError):
            pass
        max_idx = 1
        panels = [*self.cfg.get("panels", []), *(panel for workspace in self.cfg.get("workspaces", [])
                 if isinstance(workspace, dict) and isinstance(workspace.get("panels"), list)
                 for panel in workspace["panels"])]
        for p in panels:
            for x in p.get("channels", []) if isinstance(p, dict) and isinstance(p.get("channels"), list) else []:
                try:
                    max_idx = max(max_idx, int(x) + 1)
                except (TypeError, ValueError):
                    pass
        self.channel_count = max(1, min(MAX_CHANNELS, max(cfg_count, max_idx)))

        self.channel_names = [tr("通道{}", "Channel {}").format(i + 1) for i in range(MAX_CHANNELS)]
        for i, name in enumerate(self.cfg.get("channel_names", [])[:MAX_CHANNELS]):
            if isinstance(name, str) and name.strip():
                self.channel_names[i] = name.strip()[:24]

        self.channel_palette = [channel_color(i) for i in range(MAX_CHANNELS)]
        for i, color in enumerate(self.cfg.get("channel_colors", [])[:MAX_CHANNELS]):
            if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                self.channel_palette[i] = color
        self.sync_x = bool(self.cfg.get("sync_x", False))
        self._syncing_x = False
        self.channel_visible = [True] * MAX_CHANNELS
        for i, v in enumerate(self.cfg.get("visible", [])[:MAX_CHANNELS]):
            self.channel_visible[i] = bool(v)

        self.marker_history = {"undo": [], "redo": []}
        self.markers: list[dict] = []
        for item in self.cfg.get("markers", []) if isinstance(self.cfg.get("markers"), list) else []:
            if not isinstance(item, dict):
                continue
            try:
                t = float(item.get("t", 0.0))
            except (TypeError, ValueError):
                continue
            self.markers.append({
                "t": t,
                "label": str(item.get("label", ""))[:40],
                "visible": bool(item.get("visible", True)),
            })
        self.markers.sort(key=lambda m: m["t"])
        self.show_markers = bool(self.cfg.get("show_markers", True))
        self.show_marker_labels = bool(self.cfg.get("show_marker_labels", True))
        self.snap_enabled = bool(self.cfg.get("snap_enabled", False))
        try:
            self.snap_px = max(4, min(60, int(self.cfg.get("snap_px", 12))))
        except (TypeError, ValueError):
            self.snap_px = 12
        self.snap_near_point = bool(self.cfg.get("snap_near_point", True))
        width = self.cfg.get("line_width",0)
        self.line_width = width if type(width) in (int,float) and 0 <= width <= 4 else 0.
        opacity = self.cfg.get("readout_opacity", 75)
        self.readout_opacity = opacity if type(opacity) is int and 0 <= opacity <= 100 else 75
        self.separate_readings = bool(self.cfg.get("separate_readings", False))
        self.snap_mode = str(self.cfg.get("snap_mode", "point"))
        if self.snap_mode not in ("point", "all"):
            self.snap_mode = "point"
        self.auto_unfollow_zoom = bool(self.cfg.get("auto_unfollow_zoom", True))
        self.auto_unfollow_drag = bool(self.cfg.get("auto_unfollow_drag", True))
        self.save_history_enabled = bool(self.cfg.get("save_history", True))
        self._skip_history_on_close = False

        self.buffer = ChannelBuffer(self.channel_count, CAPACITY)
        from app.core.data_bus import SnapshotBus
        self.data_bus = SnapshotBus()
        self.scope = ScopeSources(self)
        self.data_bus.register("serial", lambda *a, **kw: self.buffer.snapshot_range(*a, **kw))
        self.data_bus.register("latest", lambda: self.buffer.latest())
        self._history_loaded = False
        self._load_history_file()
        self.worker: Optional[BaseSource] = None
        self.is_demo = False
        self.connected_text = tr("未连接")

        self.workspaces: list[dict] = []
        self.current_workspace = 0
        self.rows: list[ChannelRow] = []
        self.terminal_tx = deque(maxlen=256)
        self.raw_segments: deque[tuple[float, bytes]] = deque()
        self.raw_total = 0
        self.raw_paused = False
        self.plot_paused = False

        self.last_stat_t = time.perf_counter()
        self.last_frames = 0
        self.fps = 0.0
        self._last_raw_update = 0.0
        self._next_readouts = 0.0
        self.draw_ms = deque(maxlen=120)
        self._next_draw = 0.0
        self._draw_cursor = 0
        self._timed_draw = False
        self._last_plot_cost = 0.0
        self._drawn_plots = 0
        self._last_refresh_tick = None
        self._slow_paint_until = 0.0
        self._busy_until = 0.0  # Throttle only after an actual late tick.
        self._draw_components_next = False
        self._next_checkpoint = time.monotonic() + 15.0
        self._checkpoint_thread = None
        self._checkpoint_lock = threading.Lock()
        self._checkpoint_generation = 0
        self._checkpoint_ts = None
        self._tick_error = False
        self._closing = False

        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_now)

        self.qsettings = QtCore.QSettings("INFINILOG", "INFINILOG")

        self.integrated = sys.platform == "win32" and self.qsettings.value("integrated",True,type=bool)
        if self.integrated:
            self.setWindowFlag(QtCore.Qt.WindowType.FramelessWindowHint, True)
        self.keep_version = self.cfg.get("keep_version") is True
        self.update_source = self.cfg.get("update_source","auto")
        if self.update_source not in ("auto","github","gitee"):
            self.update_source = "auto"
        self._build_ui()
        decoder = self.cfg.get("active_decoder")
        if isinstance(decoder, str) and self.extensions.installed.get(decoder, {}).get("kind") == "decoder":
            self.enable_extension(decoder, True, save=False)
        self._apply_style()
        self._refresh_ports()
        self._apply_config()
        if self._backup_recovered:
            self.statusBar().showMessage(tr("已从配置备份恢复，损坏原件将另存。","Settings restored from backup. Damaged file will be kept."),12000)
        self._refresh_markers()
        self._restore_geometry()
        if self._history_loaded:
            QtCore.QTimer.singleShot(0, self._update_plots_from_buffer)
        if self._history_loaded:
            self.state_label.setText(tr("已加载历史 · {} 点", "History loaded · {} samples").format(self.buffer.count))

        self.timer = DisplayTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.set_rate(self.refresh_rate)
        self.timer.start()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        shell = QtWidgets.QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        activity = QtWidgets.QFrame()
        activity.setObjectName("activityBar")
        rail = QtWidgets.QVBoxLayout(activity)
        rail.setContentsMargins(4, 2, 4, 4)
        rail.setSpacing(6)
        shell.addWidget(activity)
        workbench = self.workbench = WorkbenchSurface()
        root = QtWidgets.QVBoxLayout(workbench)
        root.setContentsMargins(5, 0, 5, 4)
        root.setSpacing(1)
        shell.addWidget(workbench, 1)

        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(4, 0, 2, 0)
        header.setSpacing(2)
        self.project_caption = QtWidgets.QLabel()
        self.project_caption.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.project_caption.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.project_btn = ActivityButton("projects", tr("工程", "Projects"))
        self.project_caption.setParent(self.project_btn)
        self.project_caption.setStyleSheet("background: transparent; border: none; padding: 0; font-weight:600; font-size:10.5pt;")
        self.project_btn.setFixedHeight(30)
        self._update_project_name()
        self.project_btn.clicked.connect(self._choose_project)
        self.settings_btn = ActivityButton("settings", tr("设置"))
        self.settings_btn.clicked.connect(self._show_settings)
        self.help_btn = ActivityButton("help", tr("使用说明"))
        self.help_btn.clicked.connect(self._show_help)
        self.record_btn = QtWidgets.QPushButton("○ CSV")
        self.record_btn.setObjectName("captureAction")
        self.record_btn.setToolTip(tr("先选保存位置，确认后开始录制。第一列为时间（秒），其余为通道名。", "Choose a path to start. Time (s) first, then named channels."))
        self.record_btn.clicked.connect(self._toggle_recording)
        self.workbench_tabs = ModeTabs()
        self.workbench_tabs.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Expanding)
        self.workbench_tabs.setMinimumHeight(34)
        self.workbench_tabs.setObjectName("modeTabs")
        self.workbench_tabs.addTab("INFINILOG")
        self.workbench_tabs.addTab("INFINICAN")
        header.addWidget(self.workbench_tabs)
        header.insertWidget(0, self.project_btn)
        self.project_space = QtWidgets.QWidget()
        self.project_space.setStyleSheet("background:transparent;")
        self.project_space.setFixedWidth(0)
        header.insertWidget(1, self.project_space)
        tools_btn = Symbol("tools", tr("工作区工具", "Workspace tools"), None)
        tools_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.workspace_menu = tools_menu = QtWidgets.QMenu(tools_btn)
        self.sync_action = tools_menu.addAction(tr("同步时间轴", "Synchronize X axes"))
        self.sync_action.setCheckable(True)
        self.sync_action.setChecked(self.sync_x)
        self.sync_action.toggled.connect(self._set_sync_x)
        tools_menu.addAction(tr("全部跟随最新", "Follow live in all plots"), self._follow_all)
        self.layout_menu = layouts = tools_menu.addMenu(tr("布局预设", "Layouts"))
        for count, name in ((1, tr("单图", "Single")), (2, tr("左右双图", "Side by side")),
                            (4, tr("四宫格", "Four plots"))):
            layouts.addAction(name, lambda checked=False, n=count, title=name: self._preset(n, title))
        layouts.addSeparator()
        layouts.addAction(tr("恢复默认布局", "Reset layout"), self._reset_all_window_sizes)
        tools_menu.addSeparator()
        files = tools_menu.addMenu(tr("CSV 数据","CSV data"))
        files.addAction(tr("回放 CSV…", "Replay CSV…"), self._open_replay)
        files.addAction(tr("导出缓冲数据 CSV", "Export buffered CSV"), self._export_history_csv)
        files = tools_menu.addMenu(tr("模板与配置","Templates and settings"))
        files.addAction(tr("导出通道模板", "Export channel template"), lambda: self._template_file("channels", False))
        files.addAction(tr("切换通道模板", "Load channel template"), lambda: self._template_file("channels", True))
        files.addAction(tr("导出工作区模板", "Export workspace template"), lambda: self._template_file("workspaces", False))
        files.addAction(tr("切换工作区模板", "Load workspace template"), lambda: self._template_file("workspaces", True))
        files.addSeparator()
        files.addAction(tr("导入完整配置…", "Import complete settings…"), self._import_settings)
        files.addAction(tr("导出完整配置…", "Export complete settings…"), self._export_settings)
        tools_menu.addAction(tr("性能诊断", "Performance"), self._diagnostics)
        tools_btn.setMenu(tools_menu)
        tools_btn.setToolTip(tr("工作区工具", "Workspace tools"))
        self.tools_btn = tools_btn
        self.layout_actions = {}
        for key, label, sequence, callback in (
            ("undo", tr("撤销标记或布局操作", "Undo marker or layout edit"), "Ctrl+Z", self._undo_layout),
            ("redo", tr("重做标记或布局操作", "Redo marker or layout edit"), "Ctrl+Y", self._redo_layout),
        ):
            action = layouts.addAction(label, callback)
            action.setText(label + "\t" + sequence)
            action.setEnabled(False)
            self.layout_actions[key] = action
            button = Symbol(key, label, None)
            button.clicked.connect(action.trigger)
            action.enabledChanged.connect(button.setEnabled)
            button.setEnabled(action.isEnabled())
            button.setToolTip(f"{label} ({sequence})")
            button.setFixedSize(28, 30)
            header.insertWidget(header.indexOf(self.workbench_tabs), button)
            setattr(self, key + "_btn", button)
        files.addAction(tr("导出 1.3 波形模板","Export 1.3 plots"),self._legacy_template)
        self.update_task = None
        self.update_dialog = None
        self.pending_update = None
        self.cached_archive = None
        self.update_btn = QtWidgets.QToolButton()
        self.update_btn.setText(f"v{VERSION}")
        self.version_menu = update_menu = QtWidgets.QMenu(self.update_btn)
        update_menu.addAction(tr("检查更新", "Check for updates"), self._check_update)
        update_menu.addAction(tr("设置下载源", "Download source settings"), self._source_settings)
        self.release_links = links = update_menu.addMenu(tr("打开下载源", "Open release page"))
        for name, url in (("GitHub","https://github.com/tofuture-1/infinilog/releases"), ("Gitee",GITEE)):
            links.addAction(name, lambda checked=False, link=url: QtGui.QDesktopServices.openUrl(QtCore.QUrl(link)))
        update_menu.addAction(tr("本次更新", "What's new"), self._show_release_notes)
        self.update_btn.setMenu(update_menu)
        self.update_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.DelayedPopup)
        self.update_btn.clicked.connect(self._version_clicked)
        self.update_btn.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.update_btn.customContextMenuRequested.connect(lambda _: self.update_btn.showMenu())
        self.update_btn.setToolTip(tr("单击检查更新，右键或长按打开版本菜单",
                                      "Click to check updates. Right-click or hold for version options."))
        if _FROZEN and sys.platform == "win32":
            advanced = update_menu.addMenu(tr("更多更新选项", "More update options"))
            advanced.addAction(tr("从本地 ZIP 更新", "Install local ZIP"), self._local_update)
            self.install_action = update_menu.addAction(tr("安装并重启", "Install and restart"), self._resume_update)
            self.cached_archive = cached_package(_HERE)
            self.install_action.setVisible(bool(self.cached_archive))
            if self.cached_archive:
                self.update_btn.setText(tr("待安装", "Install"))
            self.auto_check = advanced.addAction(tr("启动时检查更新", "Check on startup"))
            self.auto_check.setCheckable(True)
            self.auto_check.setChecked(self.qsettings.value("checkUpdates", True, type=bool))
            self.auto_check.toggled.connect(lambda enabled: self.qsettings.setValue("checkUpdates", enabled))
        self.header_gap = QtWidgets.QWidget()
        self.header_gap.setStyleSheet("background:transparent;")
        header.addWidget(self.header_gap, 1)
        self.channel_panel_btn = SidebarToggle()
        self.channel_panel_btn.setToolTip(tr("展开或收起数据栏", "Toggle data sidebar"))
        self.channel_panel_btn.setCheckable(True)
        self.channel_panel_btn.toggled.connect(self._toggle_channel_sidebar)
        self.channel_panel_override = None

        self.receive_rate = QtWidgets.QLabel(tr("0 帧/秒"))
        self.fps_label = QtWidgets.QLabel("— FPS")
        header.addWidget(self.fps_label)
        header.insertWidget(header.indexOf(self.project_space), self.update_btn)

        main_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        main_split.setChildrenCollapsible(False)
        top_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        top_split.setChildrenCollapsible(False)

        left = QtWidgets.QScrollArea()
        left.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        left.setWidgetResizable(True)
        left.setWidget(self._build_left_panel())
        self.wheel_guard = FocusWheelGuard()
        self.wheel_guard.install(left.widget())
        self.left_scroll = left
        self.center_pages = QtWidgets.QStackedWidget()
        self.center_pages.addWidget(self._build_plot_area())
        self.header_tabs = PageTabs()
        self.workspace_strip = WorkspaceStrip(self)
        self.header_tabs.tabMoved.connect(self._move_workspace_tab)
        self.header_tabs.tabBarDoubleClicked.connect(self._rename_workspace)
        self.header_tabs.tabBarClicked.connect(self._close_plugin_details)
        self.header_tabs.currentChanged.connect(self.workspace_tabs.setCurrentIndex)
        self.header_tabs.tabCloseRequested.connect(self._close_workspace)
        self.header_tabs.setToolTip(tr("拖动排序，双击重命名", "Drag to reorder, double-click to rename"))
        self.header_tabs.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.header_tabs.customContextMenuRequested.connect(self._tab_context_menu)
        header.insertWidget(header.indexOf(self.header_gap), self.workspace_strip, 1)
        self._sync_header_tabs()
        self.can_workbench = CanWorkbench(self, _HERE,
            lambda: SettingsDialog(self, section_name="can").exec(), SKINS[self.theme])
        self.can_panel = self.can_workbench.panel
        self.can_panel.pages.tabBar().hide()
        self.can_panel.pages.currentChanged.connect(self._sync_can_selection)
        self.right_sidebar = self._build_channel_panel()
        self.right_sidebar.setMinimumWidth(221 if self.integrated else 190)
        self.sidebar = QtWidgets.QStackedWidget()
        self.connection_pages = QtWidgets.QStackedWidget()
        self.connection_pages.addWidget(left)
        can_scroll = QtWidgets.QScrollArea()
        can_scroll.setWidgetResizable(True)
        can_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        can_scroll.setWidget(self.can_panel.connection_box)
        self.connection_pages.addWidget(can_scroll)
        self.sidebar.addWidget(self.connection_pages)
        self.left_toggle.toggled.connect(lambda visible: self._slide_sidebar(self.sidebar, visible))
        top_split.addWidget(self.sidebar)
        top_split.addWidget(self.center_pages)
        top_split.addWidget(self.right_sidebar)
        top_split.setStretchFactor(0, 0)
        top_split.setStretchFactor(1, 1)
        top_split.setStretchFactor(2, 0)
        self.top_split = top_split
        self._page_settle = QtCore.QTimer(self)
        self._page_settle.setSingleShot(True)
        self._page_settle.timeout.connect(self._finish_workbench_switch)
        right = self.cfg.get("channel_width", 295)
        self.channel_width = max(190, min(950, right)) if type(right) is int else 295
        top_split.setSizes([275, max(300, self.width()-320-self.channel_width), self.channel_width])
        top_split.splitterMoved.connect(self._remember_channel_width)

        main_split.addWidget(top_split)
        self.bottom_tabs = self._build_bottom_tabs()
        self.sidebar.addWidget(self.command_presets)
        self.sidebar.addWidget(self.marker_page)
        self.sidebar.addWidget(self._scroll_bottom_page(self._build_ai_controls()))
        self.connection_btn = ActivityButton("connection", tr("连接设置", "Connection settings"))
        self.commands_btn = ActivityButton("commands", tr("命令"))
        self.markers_btn = ActivityButton("markers", tr("标记配置", "Markers"))
        self.ai_btn = ActivityButton("ai", tr("AI 设置", "AI settings"))
        self.components_btn = ActivityButton("components",tr("组件","Components"))
        self.sidebar.addWidget(library(self))
        from app.plugins.extension_panel import ExtensionPanel
        self.plugins_btn = ActivityButton("extensions", tr("插件", "Plugins"))
        self.extension_panel = ExtensionPanel(self)
        self.sidebar.addWidget(self._scroll_bottom_page(self.extension_panel))
        self.sidebar.currentChanged.connect(lambda index: self.extension_panel.refresh() if index == 5 else None)
        self.sidebar_actions = QtWidgets.QButtonGroup(self)
        for index, button in enumerate((self.connection_btn, self.commands_btn, self.markers_btn, self.ai_btn,self.components_btn,self.plugins_btn)):
            button.setCheckable(True)
            self.sidebar_actions.addButton(button, index)
            rail.addWidget(button)
        self.connection_btn.setChecked(True)
        self.sidebar_actions.idClicked.connect(self._show_sidebar_page)
        self.rail_marker = QtWidgets.QFrame(activity)
        self.rail_marker.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.rail_marker.setFixedSize(3, 24)
        self.rail_slide = QtCore.QPropertyAnimation(self.rail_marker, b"pos", self)
        self.rail_slide.setDuration(160)
        self.rail_slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.left_toggle.toggled.connect(self.rail_marker.setVisible)
        self.sidebar.currentChanged.connect(self._move_rail_marker)
        QtCore.QTimer.singleShot(0, self, lambda: self._move_rail_marker(self.sidebar.currentIndex(), False))
        self.workbench_tabs.currentChanged.connect(self._switch_workbench)

        self.bottom_tabs.currentChanged.connect(lambda index: self._update_ai_preview() if index == 1 else self._update_raw_view())
        rail.addStretch()
        for button in (self.settings_btn, self.help_btn):
            rail.addWidget(button)
        main_split.addWidget(self.bottom_tabs)
        main_split.setStretchFactor(0, 3)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([650, 245])
        from app.ui.dock_layout import arrange
        self.upper_split = top_split
        self.main_split = main_split
        main_split.splitterMoved.connect(self._fit_terminal_boundary)
        self.top_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.top_split.setChildrenCollapsible(False)
        self.top_split.addWidget(main_split)
        self.top_split.splitterMoved.connect(self._remember_channel_width)
        root.addWidget(self.top_split)
        arrange(self, self.cfg.get("dock_mode", 3))
        from app.ui.dock_layout import TerminalHeader
        self.terminal_header = TerminalHeader(self)
        self.bottom_tabs.setCornerWidget(self.terminal_header)
        self.bottom_tabs.installEventFilter(self)
        self.bottom_tabs.currentChanged.connect(self.terminal_header.arrange)
        self.bottom_tabs.tabBarDoubleClicked.connect(self.terminal_header.collapse)
        self._install_header(central,header)
        self.right_sidebar.installEventFilter(self)
        QtCore.QTimer.singleShot(0, self._place_tabs)
        self._place_tabs()
        self.drop_hint = QtWidgets.QFrame(self.centralWidget())
        self.drop_hint.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.drop_hint.setStyleSheet("background:rgba(119,159,223,45);border:2px solid #779FDF;border-radius:8px")
        self.drop_hint.hide()
        self._update_channel_sidebar()

        sb = self.statusBar()
        sb.setSizeGripEnabled(True)
        self.state_label = QtWidgets.QLabel(tr("未连接"))
        self.state_label.setStyleSheet("color:#8fa6b8;")
        self.rx_label = QtWidgets.QLabel(tr("接收 0 B"))
        self.tx_label = QtWidgets.QLabel(tr("发送 0 B"))
        self.frame_label = QtWidgets.QLabel(tr("帧 0"))
        self.drop_label = QtWidgets.QLabel(tr("重同步 0"))
        for lbl in (self.receive_rate, self.rx_label, self.tx_label, self.frame_label, self.drop_label):
            lbl.setStyleSheet("color:#7d8fa3; padding:0 8px;")
            sb.addPermanentWidget(lbl)
        self.update_btn.setStyleSheet("QToolButton {padding: 1px 6px; min-height: 18px;}"
                                      "QToolButton::menu-indicator {image:none; width:0;}")

        sb.addWidget(self.state_label, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_channel_sidebar()
        if hasattr(self, "fps_label"):
            compact = self.width() < 980 * self.ui_zoom / 100
            self.workbench_tabs.setTabText(0,"LOG" if compact else "INFINILOG")
            self.workbench_tabs.setTabText(1,"CAN" if compact else "INFINICAN")
            self._align_header()


    def _remember_channel_width(self, position, index):
        if self.right_sidebar.isVisible():
            self.channel_width = self.right_sidebar.width()
            self._align_header()
            self._schedule_save()

    def _move_rail_marker(self, index, animate=True):
        button = self.sidebar_actions.button(index)
        if button is None:
            return
        button.setChecked(True)
        target = QtCore.QPoint(button.parentWidget().width() - self.rail_marker.width(), button.y() + (button.height() - self.rail_marker.height()) // 2)
        self.rail_slide.stop()
        if animate and self.style().styleHint(QtWidgets.QStyle.StyleHint.SH_Widget_Animate):
            self.rail_slide.setStartValue(self.rail_marker.pos())
            self.rail_slide.setEndValue(target)
            self.rail_slide.start()
        else:
            self.rail_marker.move(target)

    def _show_sidebar_page(self, index):
        self.sidebar.setCurrentIndex(index)
        self.left_toggle.setChecked(True)

    def _slide_sidebar(self, panel, visible):
        if not self.isVisible() or not self.style().styleHint(QtWidgets.QStyle.StyleHint.SH_Widget_Animate):
            panel.setVisible(visible)
            return
        from app.ui.dock_layout import SidebarTransition
        for side in (self.sidebar, self.right_sidebar):
            previous = getattr(side, "_slide_overlay", None)
            if previous:
                previous.finish()
        overlay = SidebarTransition(self, panel, visible)
        panel._slide_overlay = overlay
        panel.setVisible(visible)
        panel.parentWidget().refresh()
        self._align_header()
        overlay.begin()

    def _toggle_channel_sidebar(self, visible):
        self.channel_panel_override = visible
        self._slide_sidebar(self.right_sidebar, visible)
        self._update_channel_sidebar()

    def _switch_workbench(self, index):
        self._sync_history_actions()
        # Coalesce intermediate splitter sizes into a single visible paint.
        if self.isVisible() and self.top_split.updatesEnabled():
            self.top_split.setUpdatesEnabled(False)
            self._page_settle.start(0)
        # Restore the sidebar before showing the plots so their first layout
        # already uses the final viewport width.
        if index == 0:
            self._update_channel_sidebar()
        self.connection_pages.setCurrentIndex(index)
        self.terminal_pages.setCurrentIndex(index)
        self.bottom_tabs.setTabText(self.send_tab, tr("发送报文", "Send frame") if index
                                    else tr("串口终端", "Serial terminal"))
        self.terminal_header.arrange()
        self._switch_data_panel(index)
        self._refresh_connection_lamp(time.perf_counter())
        if self.sidebar.currentIndex() != 0 and index == 1:
            self.sidebar.setCurrentIndex(0)
            self._move_rail_marker(0)
        self.center_pages.setCurrentIndex(index)
        if index != 0:
            self.workspace_strip.sync_can()
            self._update_channel_sidebar()

    def _finish_workbench_switch(self):
        self.top_split.setUpdatesEnabled(True)
        now = time.perf_counter()
        self._busy_until = max(self._busy_until, now + .6)
        # Let the newly visible widgets finish layout and paint their current
        # data before invalidating the plots and the terminal again.
        self._next_draw = max(self._next_draw, now + .08)
        self._last_raw_update = now

    def _update_channel_sidebar(self):
        if not hasattr(self, "right_sidebar"):
            return
        visible = self.channel_panel_override if self.channel_panel_override is not None else self.width() >= max(900, round(900 * self.ui_zoom / 100))
        self.channel_panel_btn.setVisible(True)
        with QtCore.QSignalBlocker(self.channel_panel_btn):
            self.channel_panel_btn.setChecked(visible)
            self.channel_panel_btn.update()
        self.right_sidebar.setVisible(visible)
        self._place_tabs()

    def _build_left_panel(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        panel.setObjectName("leftPanel")
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(2, 2, 2, 2)
        v.setSpacing(8)

        g1 = QtWidgets.QGroupBox(tr("串口连接", "Serial connection"))
        f1 = QtWidgets.QFormLayout(g1)
        f1.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        f1.setContentsMargins(8, 8, 8, 8)

        self.port_combo = QtWidgets.QComboBox()
        self._remembered_port = str(self.cfg.get("port", ""))
        self.port_combo.activated.connect(self._remember_selected_port)
        self.port_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumContentsLength(8)
        self.refresh_btn = QtWidgets.QPushButton()
        self.refresh_btn.setAccessibleName(tr("刷新串口列表"))
        self.refresh_btn.setIcon(plot_action_icon("refresh"))
        self.refresh_btn.setFixedWidth(30)
        self.refresh_btn.setToolTip(tr("刷新串口列表"))
        self.refresh_btn.clicked.connect(self._refresh_ports)
        port_row = QtWidgets.QHBoxLayout()
        port_row.setSpacing(4)
        port_row.addWidget(self.port_combo, 1)
        port_row.addWidget(self.refresh_btn)
        f1.addRow(tr("端口"), port_row)
        self.all_ports = QtWidgets.QCheckBox(tr("显示所有串口", "Show all serial ports"))
        self.all_ports.setChecked(bool(self.cfg.get("show_all_ports", False)))
        self.all_ports.toggled.connect(lambda _: self._refresh_ports())
        self.all_ports.toggled.connect(lambda _: self._schedule_save())
        f1.addRow(self.all_ports)

        self.baud_combo = QtWidgets.QComboBox()
        self.baud_combo.setEditable(True)
        self.baud_combo.addItems(BAUD_RATES)
        self.baud_combo.setCurrentText("115200")
        f1.addRow(tr("波特率"), self.baud_combo)

        self.protocol_combo = QtWidgets.QComboBox()
        self.protocol_combo.addItem(tr("JustFloat（浮点）"), "JustFloat")
        self.protocol_combo.addItem(tr("FireWater（文本）"), "FireWater")
        self.protocol_combo.addItem(tr("RawData（原始）"), "RawData")
        self.protocol_combo.setToolTip(
            tr("JustFloat: N×float32 LE + 00 00 80 7F\nFireWater: CSV 文本 + 换行\nRawData: 仅原始字节",
               "JustFloat: N×float32 LE + 00 00 80 7F\nFireWater: CSV text + newline\nRawData: raw bytes")
        )
        f1.addRow(tr("协议"), self.protocol_combo)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(6)
        self.connect_btn = QtWidgets.QPushButton(tr("连接"))
        self.connect_btn.setObjectName("primary")
        self.connect_btn.clicked.connect(self.toggle_connection)
        self.demo_btn = QtWidgets.QPushButton(tr("演示数据"))
        self.demo_btn.clicked.connect(self.toggle_demo)
        self.connection_lamp = ConnectionLamp()
        self._lamp_source = None
        self._lamp_bytes = 0
        self._lamp_opened = None
        self._lamp_last_rx = None
        self.connection_lamp.hide()
        btn_row.addWidget(self.connect_btn, 1)
        self.demo_btn.setObjectName("demoLink")
        self.demo_btn.setFlat(True)
        self.demo_btn.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        f1.addRow(btn_row)
        v.addWidget(g1)

        g2 = QtWidgets.QGroupBox(tr("串口参数"))
        f2 = QtWidgets.QFormLayout(g2)
        f2.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        f2.setContentsMargins(8, 8, 8, 8)

        self.databits_combo = QtWidgets.QComboBox()
        for bits in (5, 6, 7, 8):
            self.databits_combo.addItem(str(bits), bits)
        self.databits_combo.setCurrentText("8")
        f2.addRow(tr("数据位"), self.databits_combo)

        self.parity_combo = QtWidgets.QComboBox()
        for label, code in ((tr("无"), "N"), (tr("偶校验"), "E"), (tr("奇校验"), "O"), (tr("标记校验", "Mark"), "M"), (tr("空格", "Space"), "S")):
            self.parity_combo.addItem(label, code)
        f2.addRow(tr("校验"), self.parity_combo)

        self.stopbits_combo = QtWidgets.QComboBox()
        for label, val in (("1", 1), ("1.5", 1.5), ("2", 2)):
            self.stopbits_combo.addItem(label, val)
        f2.addRow(tr("停止位"), self.stopbits_combo)

        self.flow_combo = QtWidgets.QComboBox()
        self.flow_combo.addItem(tr("无"), (False, False, False))
        self.flow_combo.addItem("RTS/CTS", (False, True, False))
        self.flow_combo.addItem("XON/XOFF", (True, False, False))
        self.flow_combo.addItem("DSR/DTR", (False, False, True))
        f2.addRow(tr("流控"), self.flow_combo)

        self.sample_rate_spin = QtWidgets.QSpinBox()
        self.sample_rate_spin.setRange(0, 200000)
        self.sample_rate_spin.setSpecialValueText(tr("按接收时间"))
        self.sample_rate_spin.setSuffix(" Hz")
        self.sample_rate_spin.setToolTip(tr("填写设备的固定采样率，可按该频率重建波形时间轴。"))
        f2.addRow(tr("采样率"), self.sample_rate_spin)
        self.clock_channel = QtWidgets.QSpinBox()
        self.clock_channel.setRange(0, MAX_CHANNELS)
        self.clock_channel.setSpecialValueText(tr("关闭", "Off"))
        self.clock_channel.setToolTip(tr("FireWater 数值列，从 1 开始。按板端毫秒计时，优先于固定采样率。", "FireWater numeric column (1-based) in milliseconds. Overrides fixed rate."))
        f2.addRow(tr("时间列 (ms)", "Clock (ms)"), self.clock_channel)
        self.clock_channel.valueChanged.connect(self._clock_ui)
        self.protocol_combo.currentIndexChanged.connect(self._clock_ui)
        self._clock_ui()
        self.budget_hint = QtWidgets.QLabel()
        self.budget_hint.setWordWrap(True)
        f2.addRow(self.budget_hint)
        for combo in (self.baud_combo, self.protocol_combo, self.databits_combo, self.parity_combo, self.stopbits_combo):
            combo.currentTextChanged.connect(self._update_baud_budget)
        self.sample_rate_spin.valueChanged.connect(self._update_baud_budget)
        v.addWidget(g2)

        g3 = QtWidgets.QGroupBox(tr("显示"))
        f3 = QtWidgets.QFormLayout(g3)
        f3.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        f3.setContentsMargins(8, 8, 8, 8)

        self.window_spin = QtWidgets.QDoubleSpinBox()
        self.window_spin.setRange(1, 60)
        self.window_spin.setDecimals(0)
        self.window_spin.setValue(10)
        self.window_spin.setSuffix(" s")
        self.window_spin.valueChanged.connect(self._reset_follow_widths)
        f3.addRow(tr("时间窗"), self.window_spin)

        self.history_spin = QtWidgets.QDoubleSpinBox()
        self.history_spin.setRange(10, 600)
        self.history_spin.setDecimals(0)
        self.history_spin.setValue(120)
        self.history_spin.setSuffix(" s")
        self.history_spin.setToolTip(
            tr("设定历史滑条全长对应的时长。", "Set the history duration covered by the position slider.")
        )
        f3.addRow(tr("历史缓冲"), self.history_spin)

        self.snap_cb = QtWidgets.QCheckBox(tr("吸附波形"))
        self.snap_cb.setChecked(bool(self.snap_enabled))
        self.snap_cb.setToolTip(tr("鼠标靠近曲线时自动吸附到最近的数据点，并显示通道名和值"))
        self.snap_cb.toggled.connect(self._on_snap_changed)
        self.snap_spin = QtWidgets.QSpinBox()
        self.snap_spin.setRange(4, 60)
        self.snap_spin.setValue(int(self.snap_px))
        self.snap_spin.setSuffix(" px")
        self.snap_spin.setEnabled(self.snap_enabled and self.snap_mode == "point")
        self.snap_spin.valueChanged.connect(self._on_snap_changed)
        self.snap_mode_combo = QtWidgets.QComboBox()
        self.snap_mode_combo.addItem(tr("最近一点"), "point")
        self.snap_mode_combo.addItem(tr("X 轴全曲线"), "all")
        si = self.snap_mode_combo.findData(self.snap_mode)
        self.snap_mode_combo.setCurrentIndex(max(0, si))
        self.snap_mode_combo.currentIndexChanged.connect(self._on_snap_changed)
        self.snap_mode_combo.activated.connect(self._activate_cursor_mode)
        self.snap_cb.clicked.connect(lambda checked: self._activate_cursor_mode() if checked else None)
        for option in (self.snap_cb, self.snap_spin, self.snap_mode_combo):
            option.setParent(self.window_spin.parentWidget())
            option.hide()
        self.cursor_settings_btn = settings = QtWidgets.QPushButton(tr("通道与光标设置", "Channels and cursor"))
        settings.clicked.connect(lambda: self._show_settings("channels"))
        f3.addRow(settings)

        self.rx_pause_btn = QtWidgets.QPushButton(tr("停止接收"))
        self.rx_pause_btn.setCheckable(True)
        self.rx_pause_btn.setToolTip(
            tr("保持串口连接，暂停保存新收到的数据。", "Keep the port open while discarding incoming samples.")
        )
        self.rx_pause_btn.toggled.connect(self._on_rx_pause)
        self.rx_pause_btn.setEnabled(False)
        self.rx_pause_btn.hide()

        self.workspace_menu.addSeparator()
        self.pause_btn = self.workspace_menu.addAction(tr("冻结画面"))
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._on_pause)
        self.pause_btn.setToolTip(tr("只冻结绘图刷新，串口和缓冲继续接收"))
        self.clear_btn = self.workspace_menu.addAction(tr("清空数据…", "Clear data…"), self._clear_data)
        v.addWidget(g3)
        v.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        for group in (g1, g2, g3):
            group.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
            for widget in group.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindChildOption.FindDirectChildrenOnly):
                policy = widget.sizePolicy()
                if isinstance(widget, QtWidgets.QLabel):
                    widget.setStyleSheet("background: transparent;")
                    continue
                policy.setVerticalPolicy(QtWidgets.QSizePolicy.Policy.Fixed)
                widget.setSizePolicy(policy)
        v.addStretch(1)
        v.addWidget(self.demo_btn, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        return panel

    @property
    def panels(self) -> list[PlotPanel]:
        if 0 <= self.current_workspace < len(self.workspaces):
            return [p for p in self.workspaces[self.current_workspace]["panels"] if isinstance(p, PlotPanel)]
        return []

    def _all_panels(self) -> list[PlotPanel]:
        return [p for ws in self.workspaces for p in ws["panels"] if isinstance(p, PlotPanel)]

    @property
    def panel_scroll(self):
        if 0 <= self.current_workspace < len(self.workspaces):
            return self.workspaces[self.current_workspace]["scroll"]
        return None

    @property
    def panel_grid(self):
        if 0 <= self.current_workspace < len(self.workspaces):
            return self.workspaces[self.current_workspace]["layout"]
        return None

    def _build_plot_area(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(2, 0, 2, 2)
        v.setSpacing(1)

        self.workspace_tabs = QtWidgets.QTabWidget()
        self.workspace_tabs.setObjectName("workspaceTabs")
        self.workspace_tabs.setDocumentMode(True)
        self.workspace_tabs.setStyleSheet(
            "QTabWidget::pane { border: 0; background: transparent; }"
            "QTabBar { border: 0; background: transparent; }"
            "QTabWidget#workspaceTabs QTabBar::tab { padding: 6px 10px; margin-top: 0; }"
        )
        self.workspace_tabs.setTabsClosable(False)
        self.workspace_tabs.setMovable(True)
        self.workspace_tabs.tabBar().tabMoved.connect(self._move_workspace)
        self.workspace_tabs.tabBar().setExpanding(False)
        self.workspace_tabs.tabBar().setDrawBase(False)
        self.workspace_tabs.tabBar().setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.workspace_tabs.tabBar().customContextMenuRequested.connect(self._tab_context_menu)
        self.workspace_tabs.tabCloseRequested.connect(self._close_workspace)
        self.workspace_tabs.currentChanged.connect(self._switch_workspace)
        self.workspace_tabs.tabBarDoubleClicked.connect(self._rename_workspace)
        self.ws_add_btn = Symbol("add", tr("新建工作区", "New workspace"), None)
        self.ws_add_btn.setObjectName("topIcon")
        self.ws_add_btn.setToolTip(tr("新建工作区"))
        self.ws_add_btn.clicked.connect(self._add_workspace)
        corner = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(corner)
        row.setContentsMargins(0, 0, 3, 0)
        row.setSpacing(1)
        self.lock_btn = Symbol("lock", tr("锁定布局", "Lock layout"), self._lock_workspace)
        self.left_toggle = SidebarToggle()
        self.left_toggle.setProperty("leftSide", True)
        self.left_toggle.setCheckable(True)
        self.left_toggle.setChecked(True)
        self.left_toggle.setToolTip(tr("展开或收起左栏", "Toggle left sidebar"))
        self.page_list = Symbol("pages", tr("切换工作区", "Switch workspace"), None)
        self.page_list.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(self.page_list)
        menu.aboutToShow.connect(self._populate_pages)
        self.page_list.setMenu(menu)
        for button in (self.lock_btn, self.tools_btn, self.page_list,
                       self.left_toggle, self.channel_panel_btn):
            button.setFixedSize(30, 30)
            button.setStyleSheet("QToolButton { padding:0; min-height:0; border:0; }"
                                 "QToolButton::menu-indicator { image:none; width:0; }")
            row.addWidget(button)
        self.ws_add_btn.setFixedSize(30, 30)
        self.ws_add_btn.setStyleSheet("QToolButton { padding:0; border:0; min-height:0; }")
        self.workspace_corner = corner
        self.workspace_tabs.tabBar().hide()
        self.plot_pages = QtWidgets.QStackedWidget()
        self.plot_pages.addWidget(self.workspace_tabs)
        v.addWidget(self.plot_pages, 1)

        self.workspace_tabs.blockSignals(True)
        saved_ws = self.cfg.get("workspaces") if isinstance(self.cfg.get("workspaces"), list) else []
        if not saved_ws:
            saved = self.cfg.get("panels") if isinstance(self.cfg.get("panels"), list) else []
            if not saved:
                saved = [{
                    "title": tr("波形 1", "Waveform 1"),
                    "channels": list(range(min(4, self.channel_count))),
                    "auto_y": True,
                    "follow": True,
                }]
            saved_ws = [{"name": tr("波形工作区 1", "Waveform workspace 1"), "panels": saved}]
        for ws_cfg in saved_ws:
            if isinstance(ws_cfg, dict):
                self._create_workspace(ws_cfg)
        if not self.workspaces:
            self._create_workspace({"name": tr("波形工作区 1", "Waveform workspace 1"), "panels": []})
        try:
            idx = int(self.cfg.get("current_workspace", 0))
        except (TypeError, ValueError):
            idx = 0
        self.current_workspace = max(0, min(idx, len(self.workspaces) - 1))
        self.workspace_tabs.setCurrentIndex(self.current_workspace)
        self.workspace_tabs.blockSignals(False)
        self._reflow_panels()
        return w

    def _create_workspace(self, ws_cfg: dict) -> dict:
        name = str(ws_cfg.get("name") or tr("波形工作区 {}", "Waveform workspace {}").format(len(self.workspaces) + 1))[:24]
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        layout_scroll = QtWidgets.QScrollArea()
        layout_scroll.setWidgetResizable(True)
        layout_scroll.setSizeAdjustPolicy(QtWidgets.QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        layout_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        host = WorkbenchSurface()
        host.setObjectName("workspaceSurface")
        host.setAcceptDrops(True)
        host.installEventFilter(self)
        host.setProperty("surface", SKINS[self.theme][1])
        host.setProperty("dots", SKINS[self.theme][2])
        host_layout = QtWidgets.QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        host_layout.addWidget(splitter, 1)
        layout_scroll.setWidget(host)
        lay.addWidget(layout_scroll, 1)
        ws = {
            "name": name,
            "id": ws_cfg.get("id") or tree.uid(),
            "locked": bool(ws_cfg.get("layout_locked", False)),
            "tree": ws_cfg.get("layout"),
            "undo": [], "redo": [],
            "page": page,
            "scroll": layout_scroll,
            "host": host,
            "layout": host_layout,
            "splitter": splitter,
            "panels": [],
            "maximized": None,
        }
        self.workspaces.append(ws)
        self.workspace_tabs.addTab(page, name)
        self._refresh_tab_buttons()
        saved = ws_cfg.get("panels") if isinstance(ws_cfg.get("panels"), list) else []
        for cfg in saved:
            if isinstance(cfg, dict):
                self._create_panel(cfg, ws)
        if not ws["panels"]:
            self._create_panel({
                "title": tr("波形 1", "Waveform 1"),
                "channels": list(range(min(4, self.channel_count))),
                "auto_y": True,
                "follow": True,
            }, ws)
        self._reflow_workspace(ws)
        return ws

    def _create_panel(self, cfg: dict, ws: Optional[dict] = None) -> PlotPanel:
        ws = ws or (self.workspaces[self.current_workspace] if self.workspaces else None)
        if ws is None:
            raise RuntimeError("no workspace")
        if cfg.get("type", "plot") != "plot":
            panel = Component(self, cfg, PanelGrip())
            panel.frosted = self.theme != "classic"
            if panel.view:
                panel.view.apply_skin(SKINS[self.theme])
            if panel.view:
                panel.view.installEventFilter(self)
            panel.card_id = cfg.get("id") or tree.uid()
            panel.installEventFilter(self)
            ws["panels"].append(panel)
            return panel
        title = str(cfg.get("title") or tr("波形 {}", "Waveform {}").format(len(ws["panels"]) + 1))[:32]
        channels = []
        for x in cfg.get("channels", []):
            try:
                x = int(x)
            except (TypeError, ValueError):
                continue
            if 0 <= x < MAX_CHANNELS:
                channels.append(x)
        panel = PlotPanel(
            title,
            channels,
            auto_y=bool(cfg.get("auto_y", True)),
            follow=bool(cfg.get("follow", True)),
            readout=bool(cfg.get("readout", False)),
            crosshair=bool(cfg.get("crosshair", True)),
        )
        panel.card_id = cfg.get("id") or tree.uid()
        panel.installEventFilter(self)
        panel.apply_theme(self.theme)
        panel.plot.scope_menu = lambda menu: scope_tools.menu(self,panel,menu)
        panel.open_sources = lambda: scope_tools.edit(self,panel)
        try:
            scope_tools.configure(panel,cfg.get("sources",[]),False)
        except (TypeError,ValueError):
            self.statusBar().showMessage(tr("附加通道参数无效","Invalid overlay settings"),5000)
        baseline = cfg.get("bar_center", 0)
        if type(baseline) in (float, int) and -1e12 <= baseline <= 1e12:
            panel.bar_center.setValue(baseline)
        def restored(key, legacy_disabled):
            saved = cfg.get(key)
            if isinstance(saved, list):
                return {i for i in saved if type(i) is int and 0 <= i < MAX_CHANNELS}
            return set() if cfg.get("view_mode", "line") == legacy_disabled else set(channels)

        panel.line_channels = restored("line_channels", "bar")
        panel.bar_channels = restored("bar_channels", "line")
        panel.swap_requested.connect(self._swap_panels)
        panel.plot.getViewBox().sigXRangeChanged.connect(lambda _view, span: self._sync_time_axis(panel, span))
        panel.follow.clicked.connect(lambda _: self._sync_time_axis(panel, panel.plot.viewRange()[0]))
        panel.set_channels(self.channel_count, self.channel_names, self._channel_colors(), self.channel_visible)
        panel.set_markers(
            [m for m in self.markers if m.get("visible", True)],
            self.show_markers,
            self.show_marker_labels,
        )
        panel.set_snap(self.snap_enabled, self.snap_px, self.snap_near_point, self.snap_mode)
        panel.set_interaction_options(self.auto_unfollow_zoom, self.auto_unfollow_drag)
        panel.sample_lookup = self._lookup_sample(panel)
        panel.changed.connect(lambda p=panel: self._on_panel_changed(p))
        panel.close_requested.connect(lambda p=panel: self._remove_panel(p))
        panel.marker_requested.connect(self._add_marker_at)
        panel.plot.viewport().installEventFilter(self)
        panel.mark_click = MarkClick(panel.plot.viewport(), lambda: dict(MARKER_MODIFIERS).get(self.marker_modifier))
        def mark_position(point):
            view = panel.plot.getViewBox()
            scene = panel.plot.mapToScene(point.toPoint())
            if view.sceneBoundingRect().contains(scene):
                self._add_marker_at(view.mapSceneToView(scene).x(), prompt=False)
        panel.mark_click.marked.connect(mark_position)
        # Handle reading drags before the Ctrl+click marker shortcut.
        panel.plot.viewport().installEventFilter(panel.readout_layout)
        panel.readout_layout.restore(cfg.get("reading_positions"))
        self._style_readings(panel)
        panel.plot.range_export_requested.connect(lambda: self._export_region(panel))
        panel.marker_delete_requested.connect(self._delete_marker_at)
        panel.maximize_requested.connect(lambda p=panel: self._toggle_maximize(p))
        panel.new_requested.connect(lambda p=panel: self._add_panel_after(p))
        ws["panels"].append(panel)
        return panel

    def _swap_panels(self, source, target):
        for workspace in self.workspaces:
            panels = workspace["panels"]
            if source in panels and target in panels and source is not target:
                if workspace["locked"]:
                    return
                self._remember(workspace)
                workspace["tree"] = tree.replace(workspace["tree"], {source.card_id:target.card_id,target.card_id:source.card_id})
                left, right = panels.index(source), panels.index(target)
                panels[left], panels[right] = panels[right], panels[left]
                self._reflow_workspace(workspace)
                self._schedule_save()
                return

    def _set_sync_x(self, enabled):
        self.sync_x = enabled
        self._schedule_save()
        if enabled and self.panels:
            panel = next(iter(self.panels), None)
            if panel is not None:
                self._sync_time_axis(panel, panel.plot.viewRange()[0])

    def _sync_time_axis(self, source, interval):
        if (not self.sync_x or self._syncing_x or source not in self.panels):
            return
        start, end = interval
        span = end - start
        if not math.isfinite(span) or span <= 0:
            return
        self._syncing_x = True
        try:
            following = source.follow.isChecked()
            for panel in self.panels:
                if panel is not source:
                    panel.follow.setChecked(following)
                    panel.plot.setXRange(start, end, padding=0)
                if following:
                    panel.follow_width = span
        except Exception:
            write_crash("Synchronizing X axes", sys.exc_info())
        finally:
            self._syncing_x = False

    def _follow_all(self):
        previous = self._syncing_x
        self._syncing_x = True
        try:
            for workspace in self.workspaces:
                panels = [p for p in workspace["panels"] if isinstance(p,PlotPanel)]
                if not panels:
                    continue
                x0, x1 = panels[0].plot.viewRange()[0]
                span = x1 - x0
                for panel in panels:
                    panel.follow.setChecked(True)
                    if self.sync_x and math.isfinite(span) and span > 0:
                        panel.follow_width = span
            self._update_plots_from_buffer()
        except Exception:
            write_crash("Enabling Follow latest", sys.exc_info())
        finally:
            self._syncing_x = previous

    def _template_payload(self, kind):
        if kind == "channels":
            return {"type": kind, "version": 1, "names": self.channel_names,
                    "colors": self.channel_palette, "visible": self.channel_visible}
        return {"type":kind, "version":2, "workspaces":[self._workspace_state(ws) for ws in self.workspaces]}

    def _legacy_template(self):
        pages = []
        omitted = []
        for ws in self.workspaces:
            plots = []
            for card in ws["panels"]:
                if isinstance(card,PlotPanel):
                    plots.append(card.to_dict())
                else:
                    omitted.append(card.title.text())
            if plots:
                pages.append({"name":ws["name"],"panels":plots})
        QtWidgets.QMessageBox.information(self, "1.3", tr("仅导出波形，忽略布局比例及以下组件","Plot cards only. Layout ratios and these cards will be omitted") + "\n" + ", ".join(omitted))
        if pages:
            path,_ = QtWidgets.QFileDialog.getSaveFileName(self,"1.3","plots.json","JSON (*.json)")
            if path:
                write_config(path,{"type":"workspaces","version":1,"workspaces":pages})

    def _check_unlocked(self):
        names = [ws["name"] for ws in self.workspaces if ws["locked"]]
        if names:
            raise ValueError(tr("请先解锁工作区 ","Unlock workspaces first ") + ", ".join(names))

    def _apply_template(self, kind, data):
        versions = (1,2) if kind=="workspaces" else (1,)
        if not isinstance(data, dict) or data.get("type") != kind or data.get("version") not in versions:
            raise ValueError("Invalid template type or version")
        if kind == "channels":
            names, colors, visible = (data.get(key) for key in ("names", "colors", "visible"))
            if not all(isinstance(v, list) and len(v) == MAX_CHANNELS for v in (names, colors, visible)):
                raise ValueError("Expected 32 channels")
            if not all(isinstance(n, str) and 1 <= len(n.strip()) <= 24 for n in names):
                raise ValueError("Invalid channel name")
            if not all(isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in colors):
                raise ValueError("Invalid channel color")
            if not all(isinstance(v, bool) for v in visible):
                raise ValueError("Invalid channel visibility")
            self.channel_names, self.channel_palette, self.channel_visible = names[:], colors[:], visible[:]
            self._rebuild_channels(self.channel_count)
        else:
            self._check_unlocked()
            workspaces = data.get("workspaces")
            if not isinstance(workspaces, list) or not 1 <= len(workspaces) <= 20:
                raise ValueError("Expected 1–20 workspaces")
            tree.check_ids(workspaces)
            for ws in workspaces:
                tree.check_workspace(ws)
                if not isinstance(ws, dict) or not isinstance(ws.get("name"), str):
                    raise ValueError("Invalid workspace")
                if not isinstance(ws.get("panels"), list) or not 1 <= len(ws["panels"]) <= 32:
                    raise ValueError("Expected 1–32 panels in each workspace")
                for panel in ws["panels"]:
                    if panel.get("type", "plot") != "plot":
                        continue
                    if not isinstance(panel.get("channels"), list):
                        raise ValueError("Invalid panel")
                    if not all(type(i) is int and 0 <= i < MAX_CHANNELS for i in panel["channels"]):
                        raise ValueError("Invalid panel channel")
            self._disarm_cards()
            with QtCore.QSignalBlocker(self.workspace_tabs):
                for existing in self.workspaces:
                    existing["page"].deleteLater()
                self.workspace_tabs.clear()
                self.workspaces.clear()
                self.current_workspace = 0
                for ws in workspaces:
                    self._create_workspace(ws)
                self.workspace_tabs.setCurrentIndex(0)
            self._refresh_tab_buttons()
            self._sync_lock(self._active_ws())
            self._update_plots_from_buffer()
        self._schedule_save()

    def _template_file(self, kind, importing):
        dialog = QtWidgets.QFileDialog.getOpenFileName if importing else QtWidgets.QFileDialog.getSaveFileName
        path, _ = dialog(self, tr("配置模板", "Configuration template"), f"{kind}.json", "JSON (*.json)")
        if not path:
            return
        try:
            if importing:
                with Path(path).open(encoding="utf-8-sig") as stream:
                    self._apply_template(kind, json.loads(stream.read(1024 * 1024)))
            else:
                write_config(path, self._template_payload(kind))
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("配置模板", "Configuration template"), str(exc))

    def _fit_terminal_boundary(self, *_):
        # A previously dragged bottom edge must not pin an obsolete canvas
        # height after the user gives more room to the terminal.
        for ws in self.workspaces:
            ws["host"].setMinimumHeight(0)

    def _reset_all_window_sizes(self) -> None:
        for ws in self.workspaces:
            if ws["locked"]:
                continue
            self._remember(ws)
            ws["tree"] = tree.grid([p.card_id for p in ws["panels"]])
            ws["maximized"] = None
            ws["host"].setMinimumHeight(0)
            self._reflow_workspace(ws)
            ws["scroll"].verticalScrollBar().setValue(0)
        self._schedule_save()

    def _reflow_panels(self) -> None:
        if 0 <= self.current_workspace < len(self.workspaces):
            self._reflow_workspace(self.workspaces[self.current_workspace])

    def _toggle_maximize(self, panel: PlotPanel) -> None:
        ws = self.workspaces[self.current_workspace]
        ws["maximized"] = None if ws.get("maximized") is panel else panel
        self._reflow_workspace(ws)

    def _tab_context_menu(self, pos) -> None:
        menu = QtWidgets.QMenu(self)
        menu.addAction(tr("新建工作区"), self._add_workspace)
        menu.addAction(tr("重置所有窗口大小"), self._reset_all_window_sizes)
        menu.exec(self.sender().mapToGlobal(pos))

    def _move_workspace_tab(self, source, destination):
        self.workspace_tabs.tabBar().moveTab(source, destination)

    def _sync_header_tabs(self):
        if not hasattr(self, "header_tabs"):
            return
        bar = self.header_tabs
        with QtCore.QSignalBlocker(bar):
            n = self.workspace_tabs.count()
            while bar.count() > n:
                bar.removeTab(bar.count()-1)
            for i in range(n):
                name = self.workspace_tabs.tabText(i)
                if i == bar.count():
                    bar.addTab(name)
                else:
                    bar.setTabText(i, name)
            for index in range(n):
                side = QtWidgets.QTabBar.ButtonPosition.RightSide
                btn = bar.tabButton(index, side)
                if btn is None:
                    btn = TabClose(bar)
                    btn.setObjectName("tabClose")
                    btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
                    btn.setToolTip(tr("关闭工作区"))
                    btn.setFixedSize(20,20)
                    btn.setAccessibleName(tr("关闭工作区", "Close workspace"))
                    btn.clicked.connect(lambda _, button=btn: self._close_workspace(
                        bar.tabAt(button.mapTo(bar,button.rect().center()))))
                    bar.setTabButton(index,side,btn)
                btn.setVisible(n>1)
                btn.setStyleSheet("QToolButton {padding:0; min-height:0; border:0; background:transparent;}")
                btn.setEnabled(not self.workspaces[index]["locked"])
            current = self.workspace_tabs.currentIndex()
            if current >= 0:
                bar.setTabVisible(current, True)
                bar.setCurrentIndex(current)

        if bar.previous != bar.currentIndex():
            bar.animate_selection(bar.currentIndex())
        self.workspace_strip.arrange()
        bar.refresh_hover()

    def _sync_can_selection(self, index):
        if index >= 0 and self.workbench_tabs.currentIndex() == 1:
            self.workspace_strip.sync_can()

    def _populate_pages(self):
        menu = self.page_list.menu()
        menu.clear()
        if self.workbench_tabs.currentIndex() != 0:
            self.workspace_strip.sync_can()
            bar = self.workspace_strip.can_tabs
            for i in range(bar.count()):
                action = menu.addAction(bar.tabText(i))
                action.setCheckable(True)
                action.setChecked(i == bar.currentIndex())
                action.triggered.connect(lambda _, j=i: bar.setCurrentIndex(j))
            return
        for index in range(self.workspace_tabs.count()):
            action = menu.addAction(self.workspace_tabs.tabText(index).replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(index == self.current_workspace)
            action.triggered.connect(lambda _, i=index: self._activate_page(i))

    def _activate_page(self, index):
        self._close_plugin_details()
        self.workspace_tabs.setCurrentIndex(index)

    def _place_tabs(self):
        if not hasattr(self, "title_strip"):
            return
        strip = self.workspace_strip
        self._align_header()
        self.workspace_tabs.tabBar().hide()
        strip.arrange()

    def _align_header(self):
        # Leave room for the full workbench names even with long project titles.
        if not hasattr(self, "title_strip"):
            return
        x = self.center_pages.mapTo(self, QtCore.QPoint()).x()
        fixed = (self.quick_connect.width() + 54 + self.update_btn.sizeHint().width()
                 + self.undo_btn.width() + self.redo_btn.width())
        space = max(0, x - fixed) if self.sidebar.isVisible() else 0
        caption = self.project_caption
        text = caption.toolTip()
        used = min(space, caption.fontMetrics().horizontalAdvance(text) + 12) if space >= 52 else 0
        caption.setVisible(bool(used))
        self.project_btn.setFixedWidth(38 + used)
        caption.setGeometry(37, 0, max(0, used - 5), self.project_btn.height())
        caption.setText(caption.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideMiddle, caption.width()))
        self.project_space.setFixedWidth(space - used)
        width = max(55, self.fps_label.fontMetrics().horizontalAdvance("888 FPS") + 8)
        layout = self.title_strip.layout()
        tail = sum(layout.itemAt(i).widget().width() + layout.spacing()
                   for i in range(layout.indexOf(self.pin_button), layout.count()))
        minimum = width + tail - 4
        if self.right_sidebar.minimumWidth() != minimum:
            self.right_sidebar.setMinimumWidth(minimum)
        if self.right_sidebar.isVisible():
            right_x = self.right_sidebar.mapTo(self, QtCore.QPoint()).x() - self.title_strip.mapTo(self, QtCore.QPoint()).x()
            width = max(width, self.title_strip.width() - right_x - tail + 1)
        if self.fps_label.minimumWidth() != width:
            self.fps_label.setFixedWidth(width)

        # Keep one full page, Add and all workspace actions accessible even
        # when the two sidebars have been stretched independently.
        if not hasattr(self, "workspace_strip"):
            return
        reserved = sum(layout.itemAt(i).widget().width() + layout.spacing()
                       for i in range(layout.count())
                       if layout.itemAt(i).widget() not in (self.workspace_strip, self.header_gap))
        wide = self.width() - reserved >= 350
        strip = self.workspace_strip
        if wide and strip.parentWidget() is not self.title_strip:
            header = self.title_strip.layout()
            header.insertWidget(header.indexOf(self.header_gap), strip, 1)
        elif not wide and strip.parentWidget() is self.title_strip:
            self.centralWidget().layout().insertWidget(1, strip)
        self.header_gap.setVisible(not wide)
        strip.show()
        strip.arrange()

    def _refresh_tab_buttons(self) -> None:
        self._sync_header_tabs()

    def _move_workspace(self, old, new):
        self.workspaces.insert(new, self.workspaces.pop(old))
        self._refresh_tab_buttons()
        self._switch_workspace(self.workspace_tabs.currentIndex())
        self._schedule_save()

    def _close_plugin_details(self, *_):
        if self.plot_pages.count()>1:
            page = self.plot_pages.widget(1)
            self.plot_pages.setCurrentIndex(0)
            self.plot_pages.removeWidget(page)
            page.deleteLater()

    def _open_plugin_details(self, page):
        self.workbench_tabs.setCurrentIndex(0)
        self._close_plugin_details()
        self.plot_pages.addWidget(page)
        self.plot_pages.setCurrentWidget(page)

    def _switch_workspace(self, index: int) -> None:
        if index < 0 or index >= len(self.workspaces):
            return
        self.current_workspace = index
        self._sync_header_tabs()
        self._sync_lock(self.workspaces[index])
        self._refresh_markers()
        self._update_plots_from_buffer()
        self._schedule_save()

    def _open_replay(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("回放 CSV", "Replay CSV"), "", "CSV (*.csv)")
        if path:
            ReplayDialog(self, path, self._channel_colors()).show()

    def _preset(self, count, title):
        channels = [i for i in range(self.channel_count) if self.channel_visible[i]] or [0]
        panels = []
        for index in range(count):
            group = channels[index::count] or [channels[index % len(channels)]]
            panels.append({"channels": group, "bar_channels": [], "auto_y": True, "follow": True})
        ws = self._create_workspace({"name": title, "panels": panels})
        self.workspace_tabs.setCurrentWidget(ws["page"])
        self._schedule_save()

    def _add_workspace(self) -> None:
        ws = self._create_workspace({"name": tr("波形工作区 {}", "Waveform workspace {}").format(len(self.workspaces) + 1), "panels": []})
        self.workspace_tabs.blockSignals(True)
        self.workspace_tabs.setCurrentWidget(ws["page"])
        self.workspace_tabs.blockSignals(False)
        self.current_workspace = len(self.workspaces) - 1
        self._refresh_tab_buttons()
        self._reflow_panels()
        self._schedule_save()

    def _close_workspace(self, index: int) -> None:
        if len(self.workspaces) <= 1 or index < 0 or index >= len(self.workspaces):
            return
        if self.workspaces[index]["locked"]:
            return
        ws = self.workspaces.pop(index)
        self.workspace_tabs.blockSignals(True)
        self.workspace_tabs.removeTab(index)
        self.workspace_tabs.blockSignals(False)
        ws["page"].deleteLater()
        if index < self.current_workspace:
            self.current_workspace -= 1
        elif self.current_workspace >= len(self.workspaces):
            self.current_workspace = len(self.workspaces) - 1
        self.workspace_tabs.blockSignals(True)
        self.workspace_tabs.setCurrentIndex(self.current_workspace)
        self.workspace_tabs.blockSignals(False)
        self._refresh_tab_buttons()
        self._reflow_panels()
        self._refresh_markers()
        self._update_plots_from_buffer()
        self._schedule_save()

    def _rename_workspace(self, index: int) -> None:
        if index < 0 or index >= len(self.workspaces):
            return
        ws = self.workspaces[index]
        name, ok = QtWidgets.QInputDialog.getText(self, tr("重命名工作区", "Rename workspace"), tr("名称"), text=ws["name"])
        if ok and name.strip():
            ws["name"] = name.strip()[:24]
            self.workspace_tabs.setTabText(index, ws["name"])
            self._sync_header_tabs()
            self._schedule_save()

    def _add_panel(self) -> None:
        self._add_panel_after(None)

    def _add_panel_after(self, anchor: Optional[PlotPanel]) -> None:
        ws = self.workspaces[self.current_workspace]
        if ws["locked"] or len(ws["panels"])>=32:
            return
        self._remember(ws)
        n = self.channel_count
        panel = self._create_panel({
            "title": tr("波形 {}", "Waveform {}").format(len(self.panels) + 1),
            "channels": list(range(min(4, n))),
            "auto_y": True,
            "follow": True,
        }, ws)
        previous = anchor or ws["panels"][-2]
        ws["tree"] = tree.insert(ws["tree"],previous.card_id,panel.card_id,"right")
        if anchor in ws["panels"]:
            idx = ws["panels"].index(anchor) + 1
            ws["panels"].remove(panel)
            ws["panels"].insert(idx, panel)
        ws["maximized"] = None
        self._reflow_panels()
        self.panel_scroll.ensureWidgetVisible(panel)
        self._schedule_save()

    def _remove_panel(self, panel: PlotPanel) -> None:
        ws = self._active_ws()
        if ws["locked"] or len(ws["panels"])<=1 or panel not in ws["panels"]:
            return
        self._remember(ws)
        ws["tree"] = tree.replace(ws["tree"],{panel.card_id:None})
        ws["panels"].remove(panel)
        panel.setParent(None)
        panel.deleteLater()
        self._reflow_panels()
        self._schedule_save()

    def _on_panel_changed(self, panel: PlotPanel) -> None:
        self._schedule_save()

    def _show_tutorial(self):
        if getattr(self, "workbench_guide", None) is not None:
            return
        self.workbench_guide = WorkbenchGuide(self)
        self.workbench_guide.completed.connect(self._finish_tutorial)

    def _finish_tutorial(self, remember):
        self.workbench_guide = None
        if remember:
            self.tutorial_seen = True
            self._schedule_save()

    def keyPressEvent(self, event):
        # Editors consume their own Undo/Redo before events reach the window.
        focus = QtWidgets.QApplication.focusWidget()
        editors = (QtWidgets.QLineEdit, QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit,
                   QtWidgets.QAbstractSpinBox)
        if event.modifiers() == QtCore.Qt.ControlModifier and not isinstance(focus, editors):
            key = {QtCore.Qt.Key_Z: "undo", QtCore.Qt.Key_Y: "redo"}.get(event.key())
            if key and self.layout_actions[key].isEnabled():
                self.layout_actions[key].trigger()
                event.accept()
                return
        super().keyPressEvent(event)

    def _install_shortcuts(self):
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcuts.clear()
        for key, _, _, default in SHORTCUTS:
            sequence = QtGui.QKeySequence(self.shortcut_keys.get(key, default))
            if not sequence.isEmpty():
                shortcut = QtGui.QShortcut(sequence, self)
                shortcut.activated.connect(lambda action=key: self._plot_shortcut(action))
                self._shortcuts.append(shortcut)

    def _plot_shortcut(self, action):
        if self.workbench_tabs.currentIndex() != 0:
            return
        if action == "snap":
            self.snap_cb.toggle()
            return
        if action == "follow_all":
            self._follow_all()
            return
        if action == "pause_btn":
            self.pause_btn.trigger()
            return
        if action == "marker":
            latest = self.buffer.latest_ts()
            if latest is not None:
                self._add_marker_at(latest, prompt=False)
            return
        panels = [panel for panel in self.panels if panel.isVisible() and getattr(panel, action).isEnabled()]
        pos = QtGui.QCursor.pos()
        target = next((panel for panel in panels if panel.rect().contains(panel.mapFromGlobal(pos))), None)
        if target is not None or panels:
            control = getattr(target or panels[0], action)
            if isinstance(control, QtGui.QAction):
                control.trigger()
            else:
                control.click()

    def eventFilter(self, watched, event):
        if event.type() in (QtCore.QEvent.Type.Move, QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.Show) and watched is getattr(self, "right_sidebar", None):
            self._align_header()
        if event.type() == QtCore.QEvent.Type.Resize and watched is getattr(self, "bottom_tabs", None) and hasattr(self, "terminal_header"):
            self.terminal_header.arrange()
        if event.type() in (QtCore.QEvent.Type.Show, QtCore.QEvent.Type.Resize) and watched.property("comboPopup"):
            path = QtGui.QPainterPath()
            path.addRoundedRect(QtCore.QRectF(watched.rect()),8,8)
            watched.setMask(QtGui.QRegion(path.toFillPolygon().toPolygon()))
        if (event.type() == QtCore.QEvent.Type.Paint and hasattr(self,"_paint_pending")
                and (self.center_pages.currentIndex() != 0 or
                     (getattr(self,"_awaiting_plot_paint",False)
                      and isinstance(watched.parent(),ChinesePlotWidget)))):
            self._awaiting_plot_paint = False
            if not self._paint_pending:
                self._paint_pending = True
                QtCore.QTimer.singleShot(0,self,self._paint_done)
        if event.type() in (QtCore.QEvent.Type.DragEnter,QtCore.QEvent.Type.DragMove,QtCore.QEvent.Type.Drop,QtCore.QEvent.Type.DragLeave):
            if isinstance(watched,(PlotPanel,Component,WorkbenchSurface)) and self._card_event(watched,event):
                return True
        return super().eventFilter(watched, event)

    def _show_help(self) -> None:
        HelpDialog(self).exec()

    def _diagnostics(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(tr("性能诊断", "Performance"))
        layout = QtWidgets.QVBoxLayout(dialog)
        label = QtWidgets.QLabel()
        layout.addWidget(label)
        def refresh():
            worker = self.worker
            job = self.csv_job
            times = tuple(self.draw_ms) or (0,)
            metrics = [
                (tr("Rust 已解析批次", "Rust decoded batches"), getattr(getattr(worker, "parser", None), "native_batches", 0)),
                (tr("实时序号 · 串口 / CAN", "Live sequence · serial / CAN"), " / ".join(str(x.sequence) for x in self.data_bus.streams.values())),
                (tr("降采样核心", "Sampling engine"), engine_name()),
                (tr("绘图均值 / 峰值", "Draw mean / peak"), f"{sum(times)/len(times):.1f} / {max(times):.1f} ms"),
                (tr("接收帧", "Received frames"), getattr(worker, "frames", 0)),
                (tr("暂停丢弃帧", "Paused drops"), getattr(worker, "dropped_frames", 0)),
                (tr("解析重同步", "Parser resyncs"), getattr(getattr(worker, "parser", None), "resyncs", 0)),
                (tr("CSV 排队行", "CSV backlog"), getattr(job, "_pending_rows", 0)),
                (tr("CSV 已写行", "CSV rows written"), getattr(job, "rows", 0)),
            ]
            label.setText("\n".join(f"{key}    {value}" for key, value in metrics))
        timer = QtCore.QTimer(dialog)
        timer.timeout.connect(refresh)
        timer.start(500)
        refresh()
        dialog.exec()
        timer.stop()
        dialog.deleteLater()

    def _source_settings(self):
        dialog = SettingsDialog(self)
        def focus_source():
            field = dialog.update_source
            field.setFocus()
            for area in dialog.findChildren(QtWidgets.QScrollArea):
                if area.isAncestorOf(field):
                    area.ensureWidgetVisible(field)
            field.showPopup()
        QtCore.QTimer.singleShot(0, dialog, focus_source)
        dialog.exec()
        dialog.deleteLater()

    def _show_settings(self, section="") -> None:
        dialog = SettingsDialog(self, section_name=section)
        dialog.exec()
        dialog.deleteLater()

    def _style_readings(self, panel):
        panel.line_width = self.line_width
        panel._display_ts = None
        panel.readout_opacity = self.readout_opacity
        panel.readout_layout.separate = self.separate_readings
        for item in panel.readout_items.values():
            item.fill = pg.mkBrush(10, 16, 22, round(2.55*self.readout_opacity))
            item.update()
        panel.readout_layout.arrange()

    # ------------------------------------------------------------- markers
    def _refresh_markers(self) -> None:
        visible = [m for m in self.markers if m.get("visible", True)]
        for panel in self._all_panels():
            panel.set_markers(visible, self.show_markers, self.show_marker_labels)

    def _refresh_marker_table(self) -> None:
        if not hasattr(self, "marker_table"):
            return
        self.marker_table.setRowCount(0)
        for i, m in enumerate(self.markers):
            row = self.marker_table.rowCount()
            self.marker_table.insertRow(row)

            cb = QtWidgets.QCheckBox()
            cb.setChecked(bool(m.get("visible", True)))
            cb.toggled.connect(lambda checked, idx=i: self._on_marker_visible(idx, checked))
            self.marker_table.setCellWidget(row, 0, cb)

            t_item = QtWidgets.QTableWidgetItem(f"{float(m.get('t', 0.0)):.3f} s")
            t_item.setFlags(t_item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.marker_table.setItem(row, 1, t_item)

            edit = QtWidgets.QLineEdit(str(m.get("label", "")))
            edit.setMaxLength(40)
            edit.editingFinished.connect(
                lambda idx=i, widget=edit: self._on_marker_label(idx, widget.text())
            )
            self.marker_table.setCellWidget(row, 2, edit)

            btn = QtWidgets.QPushButton(tr("删除"))
            btn.clicked.connect(lambda _=False, idx=i: self._delete_marker(idx))
            self.marker_table.setCellWidget(row, 3, btn)
            self.marker_table.setRowHeight(row, 30)

    def _add_marker_latest(self) -> None:
        t = self.buffer.latest_ts()
        if t is None:
            self.statusBar().showMessage(tr("还没有收到数据，无法在最新时间添加标记", "No samples received yet"), 3000)
            return
        self._add_marker_at(t)

    def _add_marker_at(self, t: float, *, prompt=True, label="") -> None:
        try:
            t = float(t)
        except (TypeError, ValueError):
            return
        if not math.isfinite(t):
            return
        default = tr("标记 {}", "Marker {}").format(len(self.markers) + 1)
        text = label or default
        if prompt:
            text, ok = QtWidgets.QInputDialog.getText(self, tr("添加标记"),
                tr("标记名称（可留空）", "Marker name (optional)"), QtWidgets.QLineEdit.EchoMode.Normal, default)
            if not ok:
                return
        self._remember_markers()
        self.markers.append({"t": t, "label": str(text).strip()[:40], "visible": True})
        self.markers.sort(key=lambda m: float(m.get("t", 0.0)))
        self._refresh_markers()
        self._refresh_marker_table()
        self._schedule_save()

    def _on_marker_visible(self, index: int, checked: bool) -> None:
        if 0 <= index < len(self.markers):
            if self.markers[index].get("visible", True) == bool(checked):
                return
            self._remember_markers()
            self.markers[index]["visible"] = bool(checked)
            self._refresh_markers()
            self._schedule_save()

    def _on_marker_label(self, index: int, text: str) -> None:
        if 0 <= index < len(self.markers):
            label = str(text).strip()[:40]
            if self.markers[index].get("label", "") == label:
                return
            self._remember_markers()
            self.markers[index]["label"] = label
            self._refresh_markers()
            self._schedule_save()

    def _delete_marker(self, index: int) -> None:
        if 0 <= index < len(self.markers):
            self._remember_markers()
            self.markers.pop(index)
            self._refresh_markers()
            self._refresh_marker_table()
            self._schedule_save()

    def _delete_marker_at(self, t: float) -> None:
        if not self.markers:
            return
        target = float(t)
        idx = min(
            range(len(self.markers)),
            key=lambda i: abs(float(self.markers[i].get("t", 0.0)) - target),
        )
        if abs(float(self.markers[idx].get("t", 0.0)) - target) > 1e-6:
            return
        label = str(self.markers[idx].get("label", ""))
        self._remember_markers()
        self.markers.pop(idx)
        self._refresh_markers()
        self._refresh_marker_table()
        self._schedule_save()
        self.statusBar().showMessage(tr("已删除标记 {}", "Deleted marker {}").format(label or tr("未命名", "Untitled")), 3000)

    def _delete_selected_markers(self) -> None:
        if not hasattr(self, "marker_table"):
            return
        rows = sorted({i.row() for i in self.marker_table.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            self.statusBar().showMessage(tr("请先在标记表格里选中要删除的行", "Select marker rows to delete"), 3000)
            return
        self._remember_markers()
        for row in rows:
            if 0 <= row < len(self.markers):
                self.markers.pop(row)
        self._refresh_markers()
        self._refresh_marker_table()
        self._schedule_save()

    def _clear_markers(self) -> None:
        if not self.markers:
            return
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle(tr("清除标记", "Clear markers"))
        box.setText(tr("确定清除全部标记吗？", "Clear all markers?"))
        yes = box.addButton(tr("清除", "Clear"), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("取消"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self._remember_markers()
        self.markers.clear()
        self._refresh_markers()
        self._refresh_marker_table()
        self._schedule_save()

    def _on_show_markers(self, checked: bool) -> None:
        self.show_markers = bool(checked)
        self._refresh_markers()
        self._schedule_save()

    def _on_show_marker_labels(self, checked: bool) -> None:
        self.show_marker_labels = bool(checked)
        self._refresh_markers()
        self._schedule_save()

    def _activate_cursor_mode(self, *_):
        self.snap_cb.setChecked(True)
        for panel in self.panels:
            panel.crosshair.setChecked(True)
        self._on_snap_changed()

    def _on_snap_changed(self, *args) -> None:
        self.snap_enabled = bool(self.snap_cb.isChecked())
        self.snap_px = int(self.snap_spin.value())
        if hasattr(self, "snap_mode_combo"):
            self.snap_mode = str(self.snap_mode_combo.currentData() or "point")
        self.snap_spin.setEnabled(self.snap_enabled and self.snap_mode == "point")
        for panel in self._all_panels():
            panel.set_snap(self.snap_enabled, self.snap_px, self.snap_near_point, self.snap_mode)
            panel.sample_lookup = self._lookup_sample(panel)
            if panel._last_mouse_scene is not None:
                panel._on_mouse_moved(panel._last_mouse_scene)
            panel.set_interaction_options(self.auto_unfollow_zoom, self.auto_unfollow_drag)
        self._schedule_save()

    def _lookup_sample(self, panel):
        return lambda x: self.buffer.nearest_sample(x, *panel.plot.viewRange()[0])

    def _switch_data_panel(self, index):
        self._data_selections[self.data_primary.currentIndex()] = self.data_tabs.currentIndex()
        self.data_primary.setCurrentIndex(index)
        self._can_context_changed()
        self.data_tabs.setTabText(1, tr("数据源", "Sources") if index else tr("CAN 数据", "CAN data"))
        self.data_tabs.setCurrentIndex(self._data_selections[index])
        self._place_sources()

    def _place_sources(self, *_):
        self.data_tabs.setVisible(not self.stack_sources)
        for i in range(self.data_pages.count()):
            self.data_pages.widget(i).setVisible(self.stack_sources or self.data_tabs.currentIndex()==i)
        if self.stack_sources:
            self.data_pages.setSizes([380,240])

    def _inspect_can_row(self, index):
        if index.isValid():
            self.data_tabs.setCurrentIndex(0)
            if self.right_sidebar.isHidden():
                self.channel_panel_btn.setChecked(True)
                self._update_channel_sidebar()

    def _can_context_changed(self, *_):
        if not self.data_primary.currentIndex():
            self.data_tabs.setTabText(0, tr("通道数据", "Channels"))
            return
        page = self.can_panel.pages.currentWidget()
        controls = getattr(page, "controls", None)
        if controls is not None and self.can_context.indexOf(controls) < 0:
            self.can_context.addWidget(controls)
        self.can_context.setCurrentWidget(controls or self.can_panel.detail)
        self.data_tabs.setTabText(0, tr("电机调试", "Motor tools") if controls else tr("报文详情", "Frame details"))
        if controls is not None:
            self.data_tabs.setCurrentIndex(0)

    def _build_channel_panel(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        w.setObjectName("rightPanel")
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(2, 0, 2, 2)
        v.setSpacing(1)

        from app.ui.titlebar import ModeTabs
        self.data_tabs = ModeTabs()
        self.data_tabs.setFixedHeight(34)
        self.data_tabs.setExpanding(True)
        self.data_tabs.addTab(tr("通道数据","Channels"))
        self.data_tabs.addTab(tr("CAN 数据","CAN data"))
        v.addWidget(self.data_tabs)
        self.data_pages = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        self.data_pages.setChildrenCollapsible(False)
        self.stack_sources = bool(self.cfg.get("stack_sources", False))
        v.addWidget(self.data_pages, 1)
        g = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(g)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        head = QtWidgets.QHBoxLayout()
        self.channel_count_label = QtWidgets.QLabel(tr("通道数 {}", "{} channels").format(self.channel_count))
        self.channel_count_label.setStyleSheet("font-weight:600;")
        self.reset_names_btn = QtWidgets.QToolButton()
        self.reset_names_btn.setText(tr("通道设置", "Channels"))
        self.reset_names_btn.setStyleSheet("QToolButton { padding: 2px 8px; } QToolButton::menu-indicator { width: 0; image: none; }")
        self.reset_names_btn.setToolTip(tr("通道工具", "Channel tools"))
        options = QtWidgets.QMenu(self.reset_names_btn)
        options.addAction(tr("通道设置…", "Channel settings…"), lambda: self._show_settings("channels"))
        options.addAction(tr("数据质量", "Data quality"), lambda: scope_tools.show_quality(self))
        options.addAction(tr("重置名称", "Reset names"), self._reset_names)
        self.reset_names_btn.setMenu(options)
        self.reset_names_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        head.addWidget(self.channel_count_label, 1)
        head.addWidget(self.reset_names_btn)
        lay.addLayout(head)

        self.channel_scroll = QtWidgets.QScrollArea()
        self.channel_scroll.setWidgetResizable(True)
        self.channel_host = QtWidgets.QWidget()
        self.channel_layout = QtWidgets.QVBoxLayout(self.channel_host)
        self.channel_layout.setContentsMargins(0, 0, 0, 0)
        self.channel_layout.setSpacing(1)
        self.channel_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.channel_scroll.setWidget(self.channel_host)
        lay.addWidget(self.channel_scroll, 1)
        self.data_primary = QtWidgets.QStackedWidget()
        self.data_primary.addWidget(g)
        self.can_context = QtWidgets.QStackedWidget()
        self.can_context.addWidget(self.can_panel.detail)
        self.data_primary.addWidget(self.can_context)
        self.can_panel.pages.currentChanged.connect(self._can_context_changed)
        self.can_panel.table.clicked.connect(self._inspect_can_row)
        self.data_pages.addWidget(self.data_primary)
        self._data_selections = [0, 0]
        can_sources = QtWidgets.QWidget()
        stack = QtWidgets.QVBoxLayout(can_sources)
        self.source_tree = scope_tools.SourceTree(self)
        filters = QtWidgets.QHBoxLayout()
        self.signal_filter = QtWidgets.QLineEdit()
        self.signal_filter.setPlaceholderText(tr("搜索分组或信号", "Filter sources"))
        self.signal_filter.setClearButtonEnabled(True)
        self.signal_filter.setMinimumWidth(40)
        self.signal_filter.textChanged.connect(self.source_tree.filter_rows)
        filters.addWidget(self.signal_filter, 1)
        expand = QtWidgets.QToolButton()
        expand.setText("⇵")
        expand.setToolTip(tr("展开或折叠全部", "Expand or collapse all"))
        expand.clicked.connect(self.source_tree.toggle_groups)
        filters.addWidget(expand)
        stack.addLayout(filters)
        self.empty_sources = QtWidgets.QLabel(tr("暂无信号 · 从数据源添加", "No signals · Add a data source"))
        self.empty_sources.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        stack.addWidget(self.empty_sources)
        stack.setContentsMargins(4, 4, 4, 4)
        stack.addWidget(self.source_tree, 1)
        self.data_pages.addWidget(can_sources)
        self.data_tabs.currentChanged.connect(self._place_sources)
        self._place_sources()
        self.sources_btn = QtWidgets.QPushButton(tr("数据源","Data sources"))
        def choose_panel():
            if not self.panels:
                return
            names = [f"{i+1} · {p.title()}" for i,p in enumerate(self.panels)]
            choice, ok = (names[0],True) if len(names)==1 else QtWidgets.QInputDialog.getItem(
                self,tr("选择波形","Select plot"),tr("波形","Plot"),names,0,False)
            if ok:
                self.panels[names.index(choice)].open_sources()
        self.sources_btn.clicked.connect(choose_panel)
        tools = QtWidgets.QHBoxLayout()
        tools.addWidget(self.sources_btn,1)
        v.addLayout(tools)
        self._rebuild_channel_rows(self.channel_count)
        return w

    def _channel_colors(self) -> list[str]:
        return self.channel_palette

    def _rebuild_channel_rows(self, count: int) -> None:
        count = max(1, min(int(count), MAX_CHANNELS))
        for row in self.rows[count:]:
            self.channel_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        del self.rows[count:]
        for i, row in enumerate(self.rows):
            if row.edit.isReadOnly():
                row.set_name(self.channel_names[i])
            row.color = self.channel_palette[i]
            with QtCore.QSignalBlocker(row.check):
                row.check.setChecked(self.channel_visible[i])
            row.set_visible_style(self.channel_visible[i])
        for i in range(len(self.rows), count):
            row = ChannelRow(i, self.channel_palette[i], self.channel_names[i], self.channel_visible[i])
            row.set_visible_style(self.channel_visible[i])
            row.renamed.connect(self._on_rename)
            row.color_requested.connect(self._choose_channel_color)
            row.visibility_changed.connect(self._on_visibility)
            self.channel_layout.addWidget(row)
            self.rows.append(row)
        self.channel_count_label.setText(tr("通道数 {}", "{} channels").format(count))

    def _build_bottom_tabs(self) -> QtWidgets.QTabWidget:
        tabs = QtWidgets.QTabWidget()
        tabs.setTabBar(ModeTabs())
        tabs.setObjectName("utilityTabs")

        raw = QtWidgets.QWidget()
        self.raw_page = raw
        rv = QtWidgets.QVBoxLayout(raw)
        rv.setContentsMargins(4, 4, 4, 4)
        rv.setSpacing(4)

        rbar = QtWidgets.QHBoxLayout()
        self.raw_mode = QtWidgets.QComboBox()
        self.raw_mode.addItem(tr("文本"), "ASCII")
        self.raw_mode.addItem("HEX", "HEX")
        self.raw_mode.addItem(tr("协议帧", "Frames"), "FRAMES")
        self.raw_mode.setToolTip(tr("协议帧按换行或 JustFloat 帧尾合并，时间为首批字节到达时间。RawData 使用原始十六进制。",
                                    "Frames use newline or JustFloat boundaries and the first chunk time. RawData uses hex."))
        rbar.addWidget(self.raw_mode)

        self.raw_ts = QtWidgets.QCheckBox(tr("时间戳", "Timestamp"))
        self.raw_ts.setToolTip(tr("文本按行显示首批接收时间，精确到毫秒。", "Text lines show the first received chunk time in milliseconds."))
        rbar.addWidget(self.raw_ts)

        self.raw_pause_btn = QtWidgets.QPushButton(tr("停止接收"))
        self.raw_pause_btn.setCheckable(True)
        self.raw_pause_btn.setToolTip(tr("保持串口连接，暂停保存新收到的数据。",
                                        "Keep the port open while discarding incoming samples."))
        self.raw_pause_btn.toggled.connect(self._on_raw_pause)
        self.raw_pause_btn.setEnabled(False)
        self.raw_pause_btn.hide()

        self.raw_clear_btn = QtWidgets.QPushButton(tr("清空"))
        self.raw_clear_btn.clicked.connect(self._clear_raw)
        rbar.addWidget(self.raw_clear_btn)

        self.raw_copy_btn = QtWidgets.QPushButton(tr("复制"))
        self.raw_copy_btn.clicked.connect(self._copy_raw)
        rbar.addWidget(self.raw_copy_btn)

        rbar.addWidget(self.record_btn)
        rbar.addStretch(1)
        self.raw_info = QtWidgets.QLabel("0 B")
        self.raw_info.setStyleSheet("color:#7d8fa3;")
        rbar.addWidget(self.raw_info)
        self.terminal_tools = QtWidgets.QWidget()
        self.terminal_tools.setLayout(rbar)
        rbar.setContentsMargins(0, 0, 0, 0)
        rbar.setSpacing(4)
        self.terminal_tools.setObjectName("terminalTools")
        self.terminal_tools.setStyleSheet("QPushButton, QToolButton, QComboBox { min-height:0; padding: 0 5px; }")
        rv.addWidget(self.terminal_tools)

        self._raw_display_key = None
        self.raw_edit = QtWidgets.QPlainTextEdit()
        self.raw_edit.setReadOnly(True)
        self.raw_edit.setMinimumHeight(40)
        self.raw_edit.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.raw_edit.setMaximumBlockCount(6000)
        self.raw_edit.setStyleSheet(
            "font-family: Consolas, 'Cascadia Mono', monospace; font-size: 9pt;"
        )
        rv.addWidget(self.raw_edit, 1)
        self.terminal_search = QtWidgets.QLineEdit()
        self.terminal_search.setPlaceholderText(tr("查找 · Enter 下一处 · Esc 退出", "Find · Enter next · Esc close"))
        self.terminal_search.setClearButtonEnabled(True)
        self.terminal_search.hide()
        self.find_bar = QtWidgets.QWidget()
        search_row = QtWidgets.QHBoxLayout(self.find_bar)
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.addWidget(self.terminal_search, 1)
        resume = QtWidgets.QPushButton(tr("退出查找并回到最新", "Close and follow latest"))
        resume.clicked.connect(self._close_find)
        search_row.addWidget(resume)
        self.find_bar.hide()
        rv.addWidget(self.find_bar)
        search = QtWidgets.QToolButton()
        self.terminal_icons = []
        for tool, name, hint in (
            (search, "search", tr("查找", "Find") + "  Ctrl+F"),
            (self.raw_clear_btn, "clear", tr("清空")),
            (self.raw_copy_btn, "copy", tr("复制")),
        ):
            tool.setText("")
            tool.setToolTip(hint)
            tool.setAccessibleName(hint)
            self.terminal_icons.append((tool, name))
            tool.setFixedSize(28, 24)
        rbar.insertWidget(rbar.count()-1, search)
        for index in range(rbar.count()):
            control = rbar.itemAt(index).widget()
            if control is not None:
                control.setFixedHeight(26)
        search.clicked.connect(self._open_find)
        self.terminal_search.returnPressed.connect(self._find_next)
        for target in (self.raw_edit, self.terminal_search):
            QtGui.QShortcut(QtGui.QKeySequence("Ctrl+F"), target, self._open_find,
                            context=QtCore.Qt.ShortcutContext.WidgetShortcut)
        QtGui.QShortcut(QtGui.QKeySequence("Escape"), self.terminal_search, self._close_find,
                        context=QtCore.Qt.ShortcutContext.WidgetShortcut)

        send = QtWidgets.QWidget()
        sv = QtWidgets.QVBoxLayout(send)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(4)

        self.send_edit = QtWidgets.QPlainTextEdit()
        self.send_edit.setPlaceholderText(tr("输入要发送的内容…  Ctrl+回车 发送"))
        self.send_edit.setFixedHeight(max(31, self.send_edit.fontMetrics().height() + 16))

        sbar = QtWidgets.QHBoxLayout()
        sbar.addWidget(self.send_edit, 1)
        from app.ui.send_history import SendHistory
        self.send_history = SendHistory(self, sbar)
        self.send_btn = QtWidgets.QPushButton(tr("发送"))
        self.send_btn.setObjectName("primary")
        self.send_btn.clicked.connect(self._send_data)
        sbar.addWidget(self.send_btn)
        sv.addLayout(sbar)

        shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Return"), self.send_edit)
        shortcut.activated.connect(self._send_data)
        rv.addWidget(send)
        self.terminal_pages = QtWidgets.QStackedWidget()
        self.terminal_pages.addWidget(self._scroll_bottom_page(raw))
        self.terminal_pages.addWidget(self._scroll_bottom_page(self.can_panel.composer))
        self.send_tab = tabs.addTab(self.terminal_pages, tr("串口终端", "Serial terminal"))
        tabs.addTab(self._scroll_bottom_page(self._build_ai_page()), tr("AI 活动", "AI activity"))

        self.command_presets = CommandPresets(self.cfg.get("commands", []))
        self.command_presets.changed.connect(self._schedule_save)
        self.command_presets.changed.connect(self._revoke_ai_commands)
        self.command_presets.load_requested.connect(self._load_command)
        self.command_presets.send_requested.connect(self._queue_send)

        # 标记 -------------------------------------------------------------
        marker = QtWidgets.QWidget()
        mv = QtWidgets.QVBoxLayout(marker)
        mv.setContentsMargins(4, 4, 4, 4)
        mv.setSpacing(4)

        mbar = QtWidgets.QVBoxLayout()
        self.add_marker_btn = QtWidgets.QPushButton(tr("添加当前时间标记"))
        self.add_marker_btn.setObjectName("primary")
        self.add_marker_btn.clicked.connect(self._add_marker_latest)
        mbar.addWidget(self.add_marker_btn)

        self.delete_marker_btn = QtWidgets.QPushButton(tr("删除选中标记"))
        self.delete_marker_btn.clicked.connect(self._delete_selected_markers)
        mbar.addWidget(self.delete_marker_btn)

        self.show_markers_cb = QtWidgets.QCheckBox(tr("显示标记"))
        self.show_markers_cb.setChecked(bool(self.show_markers))
        self.show_markers_cb.toggled.connect(self._on_show_markers)
        mbar.addWidget(self.show_markers_cb)

        self.show_marker_labels_cb = QtWidgets.QCheckBox(tr("显示名称"))
        self.show_marker_labels_cb.setChecked(bool(self.show_marker_labels))
        self.show_marker_labels_cb.toggled.connect(self._on_show_marker_labels)
        mbar.addWidget(self.show_marker_labels_cb)

        self.clear_markers_btn = QtWidgets.QPushButton(tr("清除全部标记"))
        self.clear_markers_btn.clicked.connect(self._clear_markers)
        mbar.addWidget(self.clear_markers_btn)
        mbar.addStretch(1)
        mv.addLayout(mbar)

        self.marker_table = QtWidgets.QTableWidget(0, 4)
        self.marker_table.setHorizontalHeaderLabels([tr("显示"), tr("时间"), tr("名称"), tr("删除")])
        self.marker_table.verticalHeader().setVisible(False)
        self.marker_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.marker_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.marker_table.setMinimumHeight(100)
        self.marker_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        self.marker_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        self.marker_table.horizontalHeader().setSectionResizeMode(
            2, QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.marker_table.horizontalHeader().setSectionResizeMode(
            3, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        mv.addWidget(self.marker_table, 1)
        del_shortcut = QtGui.QShortcut(QtGui.QKeySequence.Delete, self.marker_table)
        del_shortcut.activated.connect(self._delete_selected_markers)
        self.marker_page = self._scroll_bottom_page(marker)
        self._refresh_marker_table()
        return tabs

    def _scroll_bottom_page(self, page):
        scroll = QtWidgets.QScrollArea()
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _build_ai_controls(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        tools = QtWidgets.QVBoxLayout()
        self.ai_toggle = QtWidgets.QPushButton(tr("启动本地接口"))
        self.ai_toggle.clicked.connect(self._toggle_ai)
        self.ai_copy_request = QtWidgets.QPushButton(tr("复制 AI 接入命令", "Copy AI connection command"))
        self.ai_copy_request.setEnabled(False)
        self.ai_copy_request.setObjectName("primary")
        self.ai_copy_request.setToolTip(tr("一次读取最近 50 条采样、CAN 摘要和工具权限", "Read 50 samples, CAN summary and tool permissions"))
        self.ai_copy_request.clicked.connect(self._copy_ai_request)
        self.ai_status = QtWidgets.QLabel(tr("本地接口已停止"))
        self.ai_status.setWordWrap(True)
        tools.addWidget(self.ai_toggle)
        tools.addWidget(self.ai_status)
        layout.addLayout(tools)
        self.ai_control = QtWidgets.QCheckBox(tr("全部授权", "Grant all"))
        self.ai_control.setToolTip(tr("仅限当前会话。发送须有已连接串口和有效预设。", "Session only. Sending requires a connected port and presets."))
        layout.addWidget(self.ai_control)
        self.ai_groups = {}
        for text, names in [
            (tr("视图、标记与分析", "Views, markers and analysis"), "navigate set_view set_plot add_marker publish_analysis measure_plot"),
            (tr("工作区、组件和外观", "Workspaces, components and themes"), "set_display set_extension add_component set_channels set_workspaces"),
            (tr("串口配置和连接", "Serial configuration and connection"), "set_serial refresh_ports disconnect start_demo"),
            (tr("录制和 CAN 采集", "Recording and CAN capture"), "record_csv can_capture export_plot"),
            (tr("修改命令预设", "Edit command presets"), "set_presets")]:
            box = QtWidgets.QCheckBox(text)
            self.ai_groups[box] = names.split()
            box.toggled.connect(self._sync_ai_grants)
            layout.addWidget(box)
        self.ai_allow_send = QtWidgets.QCheckBox(tr("发送已授权的串口预设", "Send authorized serial presets"))
        self.ai_allow_send.toggled.connect(self._allow_ai_sends)
        self.ai_allow_send.toggled.connect(self._sync_ai_grants)
        self.ai_control.clicked.connect(self._grant_all)
        layout.addWidget(self.ai_allow_send)
        self.ai_hint = QtWidgets.QLabel(tr("启动后默认只读串口与 CAN。勾选即时生效，关闭接口撤销授权。", "Serial and CAN are read-only by default. Grants end when the API stops."))
        self.ai_hint.setWordWrap(True)
        layout.addWidget(self.ai_hint)
        layout.addWidget(self.ai_copy_request)
        self.ai_more = more = QtWidgets.QPushButton(tr("其他接入方式", "Other integrations"))
        requests = QtWidgets.QMenu(more)
        more.setMenu(requests)
        requests.addAction(tr("复制 MCP 配置（含令牌）", "Copy MCP config (includes token)"), self._copy_mcp)
        requests.addAction(tr("导出 AI 指南与快照", "Export guide and snapshot"), self._export_ai_bundle)
        layout.addWidget(more)
        for widget in (more, self.ai_control, self.ai_allow_send, *self.ai_groups):
            widget.setEnabled(False)
        layout.addStretch(1)
        return page

    def _build_ai_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        self.ai_analysis = QtWidgets.QPlainTextEdit()
        self.ai_analysis.setReadOnly(True)
        self.ai_analysis.setMaximumHeight(160)
        self.ai_analysis.setPlaceholderText(tr("AI 分析摘要与指标", "AI analysis summary and metrics"))
        layout.addWidget(self.ai_analysis)
        self.analysis_range = None
        self.analysis_jump = QtWidgets.QPushButton()
        self.analysis_jump.hide()
        self.analysis_jump.clicked.connect(self._jump_analysis)
        layout.addWidget(self.analysis_jump)

        self.ai_events = []
        self.ai_list = QtWidgets.QComboBox()
        self.ai_list.setPlaceholderText(tr("尚无读取记录"))
        self.ai_list.currentIndexChanged.connect(self._update_ai_preview)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.ai_list, 1)
        self.ai_show_range = QtWidgets.QPushButton(tr("显示读取区间"))
        self.ai_show_range.setEnabled(False)
        self.ai_show_range.clicked.connect(self._show_ai_range)
        row.addWidget(self.ai_show_range)
        self.ai_copy_rows = QtWidgets.QPushButton(tr("复制数据 JSON", "Copy data as JSON"))
        self.ai_copy_rows.setEnabled(False)
        self.ai_copy_rows.clicked.connect(self._copy_ai_rows)
        row.addWidget(self.ai_copy_rows)
        layout.addLayout(row)

        self.ai_preview = QtWidgets.QTableWidget(0, 4)
        self.ai_preview.setHorizontalHeaderLabels([tr("通道"), tr("最新值"), "Min", "Max"])
        self.ai_preview.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ai_preview.setMinimumHeight(88)
        self.ai_preview.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.ai_preview)
        return page

    def _toggle_ai(self):
        if self.read_api is not None:
            self._revoke_ai_commands()
            self.read_api.set_control_enabled(False)
            self._poll_ai()
            self.read_api.close()
            self.read_api = None
            self.ai_status.setText(tr("本地接口已停止"))
            self.ai_toggle.setText(tr("启动本地接口"))
            self.ai_more.setEnabled(False)
            self.ai_copy_request.setEnabled(False)
            self.ai_allow_send.setEnabled(False)
            self._grant_all(False)
            for box in self.ai_groups:
                box.setEnabled(False)
            self.ai_control.setChecked(False)
            self.ai_control.setEnabled(False)
            return
        try:
            self.read_api = SampleReadServer(self.data_bus, self.channel_names[:self.channel_count])
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, tr("接口启动失败"), str(exc))
            return
        self.ai_status.setText(tr("本机接口运行中", "Local API running") + f" · {self.read_api.server.server_port}")
        self.read_api.raw_segments = tuple(self.raw_segments)
        self.ai_toggle.setText(tr("停止本地接口"))
        self.ai_more.setEnabled(True)
        self.ai_copy_request.setEnabled(True)
        self.ai_control.setEnabled(True)
        for box in self.ai_groups:
            box.setEnabled(True)
        self.ai_allow_send.setEnabled(isinstance(self.worker, SerialWorker))

    def _revoke_ai_commands(self):
        if self.read_api is not None:
            self.read_api.revoke_commands()
        with QtCore.QSignalBlocker(self.ai_allow_send):
            self.ai_allow_send.setChecked(False)
        self._sync_ai_grants()

    def _allow_ai_sends(self, allowed):
        api, worker = self.read_api, self.worker
        if (not allowed or api is None or not isinstance(worker, SerialWorker)
                or not worker.running or not worker.ser or not worker.ser.is_open):
            self._revoke_ai_commands()
            return
        presets = {}
        seen, duplicates = set(), set()
        for item in self.command_presets.presets:
            key = (item["group"], item["name"])
            if key in seen:
                duplicates.add(key)
            seen.add(key)
            data = encode_payload(item["text"], item["hex"], item["ending"], item.get("escapes", False))
            if data:
                presets[key] = data
        for key in duplicates:
            presets.pop(key, None)
        if not presets:
            self._revoke_ai_commands()
            self.statusBar().showMessage(
                tr("请先保存至少一条有内容且组内名称唯一的命令。",
                   "Save a nonempty preset with a unique name within its group first."), 6000
            )
            return
        api.command_grant = CommandGrant(lambda data, **options: worker.send(data, origin="AI TX", **options), worker.port, presets)

    def _copy_mcp(self):
        api = self.read_api
        if api is None:
            return
        config = {"mcpServers": {"infinilog": {
            "command": "python" if _FROZEN else sys.executable,
            "args": [str(Path(__file__).resolve().parent / "app/ai/ai_stdio.py")],
            "env": {"INFINILOG_PORT": str(api.server.server_port), "INFINILOG_TOKEN": api.token}}}}
        QtWidgets.QApplication.clipboard().setText(json.dumps(config, ensure_ascii=False, indent=2))

    def _export_ai_bundle(self):
        from app.ai.ai_catalog import guide
        import zipfile
        name, _ = QtWidgets.QFileDialog.getSaveFileName(self, "AI", "INFINILOG-AI.zip", "ZIP (*.zip)")
        if name and self.read_api:
            try:
                with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("SKILL.md", guide(self.read_api.TOOLS))
                    archive.writestr("context.json", json.dumps(self.read_api.read_context(), ensure_ascii=False, indent=2))
            except (OSError, ValueError) as exc:
                message_panel(self, "AI", str(exc)).open()

    def _copy_ai_request(self):
        api = self.read_api
        if api:
            url = api.url.replace("/samples", "/context")
            command = f'curl.exe --noproxy 127.0.0.1 -H "Authorization: Bearer {api.token}" -H "X-Reader: AI" "{url}"'
            QtWidgets.QApplication.clipboard().setText(command)

    def _grant_all(self, checked):
        for box in self.ai_groups:
            with QtCore.QSignalBlocker(box):
                box.setChecked(checked)
        self.ai_allow_send.setChecked(checked and self.ai_allow_send.isEnabled())
        self._sync_ai_grants()

    def _sync_ai_grants(self):
        selected = [name for box, names in self.ai_groups.items() if box.isChecked() for name in names]
        if self.read_api:
            allowed = set(selected)
            if allowed:
                allowed.add("get_state")
            if allowed != self.read_api.allowed_tools:
                self.read_api.set_allowed_tools(allowed)
        full = all(box.isChecked() for box in self.ai_groups)
        self.ai_control.setChecked(full and (not self.ai_allow_send.isEnabled() or self.ai_allow_send.isChecked()))

    def _set_ai_control(self, enabled):
        if self.read_api is not None:
            self.read_api.set_control_enabled(enabled)

    def _serial_format_controls(self):
        return {"data_bits": self.databits_combo, "parity": self.parity_combo,
                "stop_bits": self.stopbits_combo, "flow": self.flow_combo}

    def _serial_format(self):
        values = {key: combo.currentData() for key, combo in self._serial_format_controls().items()}
        values["flow"] = ("none", "rtscts", "xonxoff", "dsrdtr")[self.flow_combo.currentIndex()]
        return values

    def _serial_format_indices(self, values):
        result = {}
        for key, combo in self._serial_format_controls().items():
            if key not in values:
                continue
            value = values[key]
            if key == "flow":
                names = ("none", "rtscts", "xonxoff", "dsrdtr")
                index = names.index(value) if value in names else -1
            else:
                index = combo.findData(value) if not isinstance(value, bool) else -1
            if index < 0:
                raise ValueError(f"Invalid {key}")
            result[combo] = index
        return result

    def _apply_ai_control(self, tool, args):
        def integer(value, lower, upper):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"Expected integer in {lower}..{upper}")
            return value

        state = lambda: {
            "serial": {**self._serial_format(), "port": self.port_combo.currentData(), "baud": self.baud_combo.currentText(),
                       "protocol": self.protocol_combo.currentData(), "sample_rate": self.sample_rate_spin.value(),
                       "connected": self.worker is not None, "ports": [
                           self.port_combo.itemData(i) for i in range(self.port_combo.count())
                           if self.port_combo.itemData(i)]},
            "display": {"theme": self.theme, "window_s": self.window_spin.value(), "sync_x": self.sync_x},
        }
        if tool == "navigate":
            page = args["page"]
            side = ["connection", "commands", "markers", "ai", "components", "extensions"]
            can = ["frames", "load", "summary"]
            if page == "plugins":
                page = "extensions"
            if page in side:
                self.sidebar_actions.button(side.index(page)).click()
                self.sidebar.show()
            elif page in can:
                if not self.can_panel.mounted:
                    raise ValueError("Enable :can first")
                if page == "load" and not self.extension_active(":can-load"):
                    raise ValueError("Enable :can-load first")
                self.workbench_tabs.setCurrentIndex(1)
                self.can_panel.pages.setCurrentIndex(can.index(page))
            elif page == "log":
                self.workbench_tabs.setCurrentIndex(0)
            else:
                raise ValueError("Unknown page")
            return {"page": page}
        if tool == "add_component":
            side = args.get("side", "right")
            if side not in ("left", "right", "top", "bottom"):
                raise ValueError("Invalid side")
            card = self._add_component(args["kind"], side=side)
            if card is None:
                raise ValueError("Check kind, LOG tab, layout lock and card count")
            return {"id": card.card_id, "kind": args["kind"]}
        if tool in ("measure_plot","export_plot"):
            panel = self.panels[integer(args["index"],0,len(self.panels)-1)]
            a,b = args.get("range_s",scope_tools.limits(panel))
            if not all(type(x) in (int,float) and math.isfinite(x) for x in (a,b)) or a>=b:
                raise ValueError("Invalid measurement interval")
            if tool=="measure_plot":
                return scope_tools.report(self,panel,a,b)
            folder = Path(self.config_path).parent / "AI-recordings"
            folder.mkdir(exist_ok=True)
            return {"started":scope_tools.export(self,panel,folder/f"plot-{time.time_ns()}.csv",(a,b))}
        if tool == "set_plot":
            plots = [p for p in self._active_ws()["panels"] if isinstance(p, PlotPanel)]
            plot = plots[integer(args["index"], 0, len(plots)-1)]
            flags = ("auto_y", "follow", "readout", "crosshair")
            if any(type(args[k]) is not bool for k in flags if k in args):
                raise ValueError("Expected boolean flags")
            serial = args.get("channels")
            if "channels" in args and (not isinstance(serial,list) or any(type(i) is not int or not 0<=i<self.channel_count for i in serial)):
                raise ValueError("Invalid serial channels")
            if "range_s" in args:
                a, b = args["range_s"]
                if not all(type(x) in (int, float) and math.isfinite(x) and abs(x)<1e12 for x in (a,b)) or b-a<1e-6 or args.get("follow"):
                    raise ValueError("Invalid range or conflicting follow")
            if "sources" in args:
                scope_tools.configure(plot,args["sources"])
            if serial is not None:
                plot.select_channels(serial)
            if "range_s" in args:
                plot.follow.setChecked(False)
                plot.set_time_view(a, b)
            for key in flags:
                if key in args:
                    getattr(plot, key).setChecked(args[key])
            return {key: getattr(plot, key).isChecked() for key in flags}
        if tool == "start_demo":
            if self.worker is not None:
                raise ValueError("Disconnect first")
            self._start_demo()
            return state()
        if tool == "set_view":
            index = integer(args.get("workspace", self.current_workspace), 0, len(self.workspaces)-1)
            if any(type(args[k]) is not bool for k in ("freeze", "snap", "follow_all") if k in args):
                raise ValueError("Expected boolean")
            if args.get("language", self.language) not in ("zh", "en"):
                raise ValueError("Unknown language")
            self.workspace_tabs.setCurrentIndex(index)
            if "language" in args:
                self._choose_language(args["language"])
            if "freeze" in args:
                self.pause_btn.setChecked(args["freeze"])
            if "snap" in args:
                self.snap_cb.setChecked(args["snap"])
            if args.get("follow_all"):
                self._follow_all()
            elif "follow_all" in args:
                for panel in self._all_panels():
                    panel.follow.setChecked(False)
            return {"workspace": index, "freeze": self.pause_btn.isChecked(), "snap": self.snap_cb.isChecked()}
        if tool == "add_marker":
            t, label = args["time_s"], args.get("label", "")
            if type(t) not in (int, float) or not math.isfinite(t) or not isinstance(label, str) or len(label)>40:
                raise ValueError("Invalid marker")
            self._add_marker_at(t, prompt=False, label=label)
            return {"time_s": t, "count": len(self.markers)}
        if tool == "set_extension":
            key, enabled = args["id"], args["enabled"]
            if (key not in self.extensions.installed and key not in self.components.builtins) or type(enabled) is not bool:
                raise ValueError("Unknown extension or invalid flag")
            if self.extension_active(key) != enabled:
                self.enable_extension(key, enabled)
            self.extension_panel.refresh()
            return {"id": key, "active": self.extension_active(key)}
        if tool == "can_capture":
            c, action = self.can_panel, args["action"]
            if action in ("discover", "start") and not c.adapter:
                raise ValueError("Enable :can and :dm-can first")
            if action == "discover" and not c.operation:
                c.discover()
            elif action == "stop":
                c.stop()
            elif action == "start":
                if c.operation or (c.total and args.get("clear_previous") is not True):
                    raise ValueError("Busy or retained frames; inspect status and explicitly authorize clear_previous")
                index = integer(args["index"], 0, c.devices.count()-1)
                if c.devices.itemData(index) is None:
                    raise ValueError("No device")
                c.devices.setCurrentIndex(index)
                c._toggle()
            elif action != "status":
                raise ValueError("Unknown action or busy")
            return {"devices": [c.devices.itemText(i) for i in range(c.devices.count())],
                    "enabled": c.mounted, "adapter_enabled": c.adapter is not None, "operation": c.operation, "connected": c.opened, "frames": c.total}
        if tool == "record_csv":
            action = args["action"]
            if action == "start":
                if self.worker is None or self.csv_job:
                    raise ValueError("Connect a source and finish any pending export first")
                folder = Path(self.config_path).parent / "AI-recordings"
                folder.mkdir(exist_ok=True)
                self._begin_csv(str(folder / f"capture-{time.time_ns()}.csv"), self.worker)
                self.ai_recording = self.csv_job
            elif action == "stop":
                if not self.csv_job or self.csv_job is not getattr(self, "ai_recording", None):
                    raise ValueError("No AI recording")
                self._finish_recording()
            elif action != "status":
                raise ValueError("Unknown action")
            job = getattr(self, "ai_recording", None)
            return {"running": bool(job and job.is_alive()), "path": job.path if job else None,
                    "rows": job.rows if job else 0, "error": str(job.error or "") if job else ""}
        if tool == "get_state":
            from app.ui.projects import project_name
            return {**state(), "project":project_name(self.config_path,CONFIG_PATH),
                    "scope_quality":self.scope.quality(), "signals":self.can_panel.decoder,
                    "plot_export":getattr(self,"scope_export",None), "themes": list(SKINS), "workspace": self.current_workspace,
                    "freeze": self.pause_btn.isChecked(), "snap": self.snap_cb.isChecked(),
                    "component_kinds": self.components.kinds(),
                    "extensions": [dict(id=k, kind=v["kind"], version=v["version"], active=self.extension_active(k))
                                   for k, v in {**self.components.builtins, **self.extensions.installed}.items()], "channels": self._template_payload("channels"),
                    "workspaces": self._template_payload("workspaces"), "commands": self.command_presets.presets}
        if tool == "refresh_ports":
            self._refresh_ports()
            return state()
        if tool == "disconnect":
            self._stop_source()
            return state()
        if tool == "set_serial":
            format_indices = self._serial_format_indices(args)
            baud = integer(args.get("baud", int(self.baud_combo.currentText())), 1, 10000000)
            sample = integer(args.get("sample_rate", self.sample_rate_spin.value()), 0, 200000)
            protocol = args.get("protocol", self.protocol_combo.currentData())
            port = args.get("port", self.port_combo.currentData())
            reconnect = args.get("reconnect", False)
            index = self.port_combo.findData(port)
            if protocol not in PROTOCOLS or (port is not None and index < 0) or not isinstance(reconnect, bool):
                raise ValueError("Unknown port or protocol, or invalid reconnect value")
            if reconnect and (not port or any(tag in self.port_combo.itemText(index).lower() for tag in ("bluetooth", "蓝牙"))):
                raise ValueError("Select a non-Bluetooth serial port for automatic reconnect")
            if self.worker is not None and not reconnect:
                raise ValueError("Disconnect or request reconnect before changing serial settings")
            if self.worker is not None:
                self._stop_source()
            if index >= 0:
                self.port_combo.setCurrentIndex(index)
            self.baud_combo.setCurrentText(str(baud))
            self.protocol_combo.setCurrentIndex(self.protocol_combo.findData(protocol))
            self.sample_rate_spin.setValue(sample)
            for combo, setting in format_indices.items():
                combo.setCurrentIndex(setting)
            self._schedule_save()
            if reconnect:
                self._start_serial()
            return state()
        if tool == "set_display":
            theme = args.get("theme", self.theme)
            window = args.get("window_s", self.window_spin.value())
            sync = args.get("sync_x", self.sync_x)
            if theme not in SKINS or type(window) not in (int, float) or not 1 <= window <= 60 or not isinstance(sync, bool):
                raise ValueError("Invalid display options")
            self.select_skin(theme)
            self.extension_panel.refresh()
            self.window_spin.setValue(window)
            self.sync_action.setChecked(sync)
            self._schedule_save()
            return state()
        if tool in ("set_channels", "set_workspaces"):
            self._apply_template(tool.removeprefix("set_"), args["template"])
            return {"applied": tool}
        if tool == "set_presets":
            self.command_presets.presets = validate_presets(args["commands"])
            self.command_presets._refresh()
            self.command_presets.changed.emit()
            return {"count": len(self.command_presets.presets)}
        if tool == "publish_analysis":
            title, summary, metrics = args["title"], args["summary"], args.get("metrics", {})
            if (not isinstance(title, str) or not isinstance(summary, str)
                    or len(title) > 120 or len(summary) > 5000 or not isinstance(metrics, dict)
                    or len(metrics) > 30 or any(
                        type(value) not in (str, int, float, bool, type(None))
                        or (isinstance(value, float) and not math.isfinite(value))
                        for value in metrics.values())):
                raise ValueError("Invalid analysis summary or metrics")
            interval = args.get("range_s")
            points = args.get("anomalies_s", [])
            if not isinstance(points, list) or len(points) > 32:
                raise ValueError("Expected at most 32 anomaly times")
            if interval is not None or points:
                if (not isinstance(interval, list) or len(interval) != 2
                        or any(type(x) not in (int, float) or not math.isfinite(x) for x in interval + points)
                        or interval[0] >= interval[1] or any(not interval[0] <= x <= interval[1] for x in points)):
                    raise ValueError("Invalid waveform interval or anomaly times")
                points = sorted(set(points))
                self.analysis_range = (*interval, points)
                self.analysis_jump.setText(tr("定位波形", "Locate waveform") +
                                           f"   {interval[0]:g} – {interval[1]:g} s   ·   {len(points)} " +
                                           tr("处异常", "anomalies"))
            else:
                self.analysis_range = None
            self.analysis_jump.setVisible(self.analysis_range is not None)
            self.ai_analysis.setPlainText("\n".join([title, "", summary, "",
                                                     *(f"{name}   {value}" for name, value in metrics.items())]))
            return {"displayed": True}
        raise ValueError("Unknown tool")

    def _poll_ai(self):
        api = self.read_api
        if api is None:
            return
        api.process_control(self._apply_ai_control)
        enabled = isinstance(self.worker, SerialWorker) and bool(
            self.worker.running and self.worker.ser and self.worker.ser.is_open
        )
        if self.ai_allow_send.isEnabled() != enabled:
            self.ai_allow_send.setEnabled(enabled)
            self._sync_ai_grants()
        if not enabled and api.command_grant is not None:
            self._revoke_ai_commands()
        api.names = tuple(self.channel_names[:self.channel_count])
        events = api.drain()
        if not events:
            return
        # Keep the current selection when someone is inspecting a prior read.
        old_index = self.ai_list.currentIndex()
        follow = old_index >= len(self.ai_events) - 1
        excess = max(0, len(self.ai_events) + len(events) - 16)
        with QtCore.QSignalBlocker(self.ai_list):
            self.ai_events.extend(events)
            del self.ai_events[:excess]
            for _ in range(excess):
                self.ai_list.removeItem(0)
            for event in events:
                rows = event.payload.get("rows", [])
                at = time.strftime("%H:%M:%S", time.localtime(event.received_at))
                span = f" · {rows[0][0]:.3f}–{rows[-1][0]:.3f} s" if rows else ""
                if "stream" in event.payload:
                    amount = f'{event.payload["stream"]} · {event.payload["count"]} · #{event.payload["cursor"]}'
                elif event.payload.get("source") == "context":
                    amount = f'/context · {len(rows)} + CAN {(event.payload.get("can") or {}).get("total", 0)}'
                elif event.payload.get("source")=="can":
                    amount = event.payload["endpoint"] + " · " + str(len(event.payload.get("frames",[])) if "frames" in event.payload else event.payload["total"])
                elif "control" in event.payload:
                    action = event.payload["control"]
                    amount = f'{action["tool"]} · {action["status"]} · {action.get("elapsed_ms",0):g} ms'
                elif "command" in event.payload:
                    command = event.payload["command"]
                    amount = f'{command["name"]} · {self._ai_command_status(command["status"])}'
                elif "chunks" in event.payload:
                    amount = fmt_bytes(sum(chunk["bytes"] for chunk in event.payload["chunks"]))
                else:
                    amount = tr("{} 采样点", "{} samples").format(len(rows))
                self.ai_list.addItem(f"{at} · {event.reader} · {amount}{span}")
            self.ai_list.setCurrentIndex(len(self.ai_events) - 1 if follow else max(0, old_index - excess))
        self.statusBar().showMessage(tr("本地客户端记录已更新", "Local client activity updated"), 2500)
        if self.ai_list.isVisible():
            self._update_ai_preview()
        self.ai_show_range.setEnabled(bool(self._selected_ai_payload().get("rows")))
        self.ai_copy_rows.setEnabled(True)

    def _selected_ai_payload(self):
        index = self.ai_list.currentIndex()
        return self.ai_events[index].payload if 0 <= index < len(self.ai_events) else {}

    def _ai_command_status(self, status):
        return {
            "sent": tr("已写入串口", "Written to port"),
            "partial": tr("部分写入", "Partial write"),
            "failed": tr("写入失败", "Write failed"),
            "cancelled": tr("已取消", "Cancelled"),
        }[status]

    def _update_ai_preview(self):
        payload = self._selected_ai_payload()
        channels, rows = payload.get("channels", []), payload.get("rows", [])
        self.ai_show_range.setEnabled(bool(rows))
        self.ai_copy_rows.setEnabled(bool(payload))
        if payload.get("source")=="can":
            if "frames" in payload:
                labels = [tr("序号","No."),tr("时间","Time"),"ID","HEX"]
                data = [(r["seq"],r["time"],hex(r["id"]),r["data"]) for r in payload["frames"]]
            elif "groups" in payload:
                labels = ["ID",tr("累计","Count"),tr("间隔 ms","Delta ms"),tr("解码 / 原文","Decoded / raw")]
                data = [(hex(r["id"]),r["count"],r["delta_ms"],
                         " · ".join(f"{s['name']} {s['value']:g}{s['unit']}" for s in r["signals"]) or r["data"])
                        for r in payload["groups"]]
            elif "ids" in payload:
                labels = ["ID",tr("扩展","Extended"),tr("帧数","Frames"),""]
                data = [(hex(r["id"]),r["extended"],r["count"],"") for r in payload["ids"]]
            else:
                labels = [tr("设备","Device"),tr("帧数","Frames"),"fps",tr("负载","Load")]
                data = [(payload.get("device",""),payload["total"],payload.get("fps",0),f'{payload.get("load",0):.1%}')]
            self.ai_preview.clearContents()
            self.ai_preview.setHorizontalHeaderLabels(labels)
            self.ai_preview.setRowCount(len(data))
            for i,row in enumerate(data):
                for j,value in enumerate(row):
                    self.ai_preview.setItem(i,j,QtWidgets.QTableWidgetItem(str(value)))
            return
        if "stream" in payload:
            self.ai_preview.clearContents()
            self.ai_preview.setHorizontalHeaderLabels([tr("来源","Source"), tr("序号","Cursor"), tr("数量","Count"), tr("漏读","Missed")])
            self.ai_preview.setRowCount(1)
            for i, key in enumerate(("stream", "cursor", "count", "missed")):
                self.ai_preview.setItem(0, i, QtWidgets.QTableWidgetItem(str(payload[key])))
            return
        if "control" in payload and payload.get("source") != "context":
            action = payload["control"]
            self.ai_preview.clearContents()
            self.ai_preview.setHorizontalHeaderLabels([tr("命令"), tr("结果", "Result"), "Args", "Output"])
            self.ai_preview.setRowCount(1)
            for index, value in enumerate((action["tool"], action["status"],
                                           json.dumps(action["args"], ensure_ascii=False),
                                           json.dumps(action.get("result", action.get("error", "")), ensure_ascii=False))):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(value)
                self.ai_preview.setItem(0, index, item)
            return
        if "command" in payload:
            command = payload["command"]
            self.ai_preview.setHorizontalHeaderLabels([tr("命令"), tr("端口"), tr("结果", "Result"), "HEX"])
            self.ai_preview.setRowCount(1)
            self.ai_preview.clearContents()
            for i, value in enumerate((
                f'{command["group"]}/{command["name"]}' if command["group"] else command["name"],
                command["port"], self._ai_command_status(command["status"]), command["hex"],
            )):
                cell = QtWidgets.QTableWidgetItem(value)
                cell.setToolTip(value)
                self.ai_preview.setItem(0, i, cell)
            return
        if "chunks" in payload:
            self.ai_preview.setHorizontalHeaderLabels([tr("时间"), tr("字节", "Bytes"), "HEX", ""])
            self.ai_preview.setRowCount(len(payload["chunks"]))
            for i, chunk in enumerate(payload["chunks"]):
                at = time.strftime("%H:%M:%S", time.localtime(chunk["received_at"]))
                for j, value in enumerate((at, str(chunk["bytes"]), chunk["hex"])):
                    cell = QtWidgets.QTableWidgetItem(value)
                    cell.setToolTip(value)
                    self.ai_preview.setItem(i, j, cell)
            return
        self.ai_preview.setHorizontalHeaderLabels([tr("通道"), tr("最新值"), "Min", "Max"])
        self.ai_preview.setRowCount(len(channels))
        for i, channel in enumerate(channels):
            values = [row[i + 1] for row in rows if row[i + 1] is not None]
            stats = (rows[-1][i + 1], min(values), max(values)) if values else (None,) * 3
            cells = [f'{channel["index"]}  {channel["name"]}', *(
                "—" if number is None else f"{number:.6g}" for number in stats
            )]
            for j, cell in enumerate(cells):
                self.ai_preview.setItem(i, j, QtWidgets.QTableWidgetItem(cell))

    def _copy_ai_rows(self):
        payload = self._selected_ai_payload()
        if payload:
            QtWidgets.QApplication.clipboard().setText(json.dumps(payload, ensure_ascii=False))

    def _jump_analysis(self):
        if self.analysis_range is None:
            return
        start, end, points = self.analysis_range
        oldest, latest = self.buffer.oldest_ts(), self.buffer.latest_ts()
        if oldest is None or start < oldest or end > latest:
            self.statusBar().showMessage(tr("该区间已超出缓存", "Interval outside buffer"), 5000)
            return
        self.workbench_tabs.setCurrentIndex(0)
        self.pause_btn.setChecked(False)
        for panel in self.panels:
            panel.set_time_view(start, end)
        existing = {item["t"] for item in self.markers}
        if any(stamp not in existing for stamp in points):
            self._remember_markers()
        for stamp in points:
            if stamp in existing:
                continue
            self.markers.append({"t": stamp, "label": tr("AI 异常", "AI anomaly"), "visible": True})
        self.markers.sort(key=lambda item: item["t"])
        self._refresh_markers()
        self._refresh_marker_table()
        self._update_plots_from_buffer()
        self._schedule_save()

    def _show_ai_range(self):
        self.workbench_tabs.setCurrentIndex(0)
        rows = self._selected_ai_payload().get("rows", [])
        if rows:
            start, end = rows[0][0], rows[-1][0]
            self.pause_btn.setChecked(False)
            for panel in self.panels:
                panel.set_time_view(start, max(end, start + 0.001))
            self._update_plots_from_buffer()

    # ------------------------------------------------------------- styling
    def _apply_style(self, preview=None) -> None:
        theme = preview or self.theme
        self.active_skin = SKINS[theme]
        accent, surface, edge, _ = SKINS[theme]
        base = "classic" if theme == "classic" else "studio"
        light = QtGui.QColor(surface).lightness() > 150
        self.terminal_header.grip.preview.tint = QtGui.QColor(accent)
        self.channel_panel_btn.setProperty("accent",accent)
        self.left_toggle.setProperty("accent", accent)
        self.rail_marker.setStyleSheet(f"background:{accent}; border:0; border-radius:1px;")
        for bar in (self.workbench_tabs, self.data_tabs, self.bottom_tabs.tabBar(), self.header_tabs, self.workspace_strip.can_tabs, self.can_panel.subpages):
            bar.setProperty("surface", edge if bar is self.workbench_tabs else surface)
            bar.setProperty("accent", accent)
            bar.setProperty("ink", "#354563" if light else "#ffffff" if bar is self.workbench_tabs else "#c5cee0")
            bar.update()
        self.header_tabs.refresh_hover()
        self.ws_add_btn.setProperty("ink", "#354563" if light else "#c5cee0")
        self.workbench_tabs.setProperty("activeSurface", surface)
        self.workbench_tabs.update()
        self.workbench.setProperty("surface", surface)
        self.workbench.setProperty("dots", edge)
        self.workbench.update()
        for workspace in self.workspaces:
            host = workspace["host"]
            host.setProperty("surface", surface)
            host.setProperty("dots", edge)
            host.update()
        self.refresh_btn.setIcon(plot_action_icon("refresh", "#405675" if light else "#b7c5da"))
        for button in self.findChildren(ActivityButton):
            button.setProperty("accent", accent)
            button.setProperty("iconInk", "#405675" if light else "#b7c5da")
            button.update()
        skin_dir = os.path.join(getattr(sys, "_MEIPASS", _HERE), "themes")
        with open(os.path.join(skin_dir, base + ".qss"), encoding="utf-8") as sheet:
            stylesheet = re.sub(r"([\d.]+)pt", lambda m: f"{float(m[1]) * self.ui_zoom / 100:g}pt", sheet.read())
            if light:
                stylesheet += (Path(skin_dir) / "light.qss").read_text(encoding="utf8")
            QtCore.QDir.setSearchPaths("skinassets", [skin_dir])
            stylesheet += """
            QWidget#titleStrip { background: @title; border: none; }
            QWidget#titleStrip QLabel, QWidget#titleStrip QTabBar#modeTabs,
            QWidget#titleStrip QToolButton {
                background: transparent; color: @headerInk; border: none; margin: 0;
            }
            QWidget#titleStrip QTabBar#modeTabs::tab {
                background: transparent; color: @headerInk; border: none; border-radius: 0;
                border-bottom: 2px solid transparent; padding: 5px 13px 3px; font-weight: 600;
            }
            QWidget#titleStrip QToolButton { padding: 4px 9px; border-radius: 5px; }
            QWidget#workspaceStrip QToolButton { background: transparent; border: 0; color: @headerInk; }
            QWidget#workspaceStrip QToolButton:hover { background: @edge; }
            QTabBar#canSubpages::tab { border: none; padding: 5px 12px; margin-right: 4px; border-radius: 5px; }
            QTabBar#canSubpages::tab:selected { color: #779FDF; background: @edge; }
            QTabBar#workspaceHeaderTabs::tab { background: transparent; color: @headerInk;
                border: 0; border-top-left-radius: 7px; border-top-right-radius: 7px; }
            QTabBar#workspaceHeaderTabs::tab:hover:!selected { background: @surface; color: #779FDF; }
            QTabBar#workspaceHeaderTabs::tab:selected { background: @edge; color: @headerInk; }
            QWidget#titleStrip QToolButton#captionControl { padding: 0; }
            QWidget#titleStrip QToolButton:checked { color: #779FDF; }
            QWidget#titleStrip QToolButton:hover {
                background: @edge;
            }
            QWidget#titleStrip QToolButton:pressed { background: @edge; color: #779FDF; }
            QWidget#panelCard QToolButton#plotAction, QWidget#panelCard QPushButton, QWidget#panelCard QLineEdit {
                background: @surface; border: 1px solid @edge; }
            QWidget#panelCard QPushButton:hover, QWidget#panelCard QToolButton#plotAction:hover { border-color: #779FDF; }
            QCheckBox#rowCheck { padding: 0; margin: 0; border: none; min-width: 18px; }
            QComboBox, QSpinBox, QDoubleSpinBox { padding-right: 24px; }
            QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {
                subcontrol-origin: padding; right: 3px; width: 18px; border: none; background: transparent;
            }
            QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-position: top right; }
            QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-position: bottom right; }
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(skinassets:up.svg); width: 8px; height: 5px; }
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(skinassets:down.svg); width: 8px; height: 5px; }
            QComboBox QAbstractItemView { background: @surface; border: 1px solid @edge; border-radius: 8px;
                padding: 3px; outline: 0; selection-background-color: transparent; }
            QComboBox QAbstractItemView::item { padding: 4px 6px; border-radius: 5px; }
            QComboBox QAbstractItemView::item:selected { background: #779FDF; color: @selectedInk; }
            QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; right: 3px;
                width: 18px; border: none; background: transparent; }
            QComboBox::down-arrow { image: url(skinassets:down.svg); width: 10px; height: 6px; }
            """
            if theme.startswith("ext-"):
                spec = self.extension_themes[theme[4:]]
                radius, pad = spec.get("radius", 4), spec.get("padding", 4)
                stylesheet += f"""
                    QPushButton, QLineEdit, QComboBox, QAbstractSpinBox {{
                        border-radius: {radius}px; padding-top: {pad}px; padding-bottom: {pad}px;
                    }}
                    QListWidget::item {{ border-radius: {radius}px; padding: {pad}px; }}
                    QListWidget::item:selected {{ background: {edge}; border-left: 3px solid {accent}; }}
                """
            from app.ui.dialogs import dialog_style
            from app.ui.theme_details import themed_controls
            stylesheet += dialog_style(self.active_skin)
            stylesheet += themed_controls(self.active_skin, self.ui_zoom)
            stylesheet += " QPushButton#cursorControl:checked { color: @selectedInk; background: #779FDF; }"
            self.setStyleSheet(stylesheet.replace("@title", QtGui.QColor(surface).darker(108 if light else 150).name()).replace("@headerInk", "#354563" if light else "#c5cee0").replace("#202c3c", QtGui.QColor(surface).lighter(115).name()).replace("@selectedInk","#101925" if QtGui.QColor(accent).lightness()>145 else "white").replace("#779FDF", accent).replace("@surface", surface).replace("@edge", edge))
        # Account for the active theme's form metrics and scrollbar width.
        left = self.left_scroll
        form_width = left.widget().minimumSizeHint().width() + left.verticalScrollBar().sizeHint().width()
        self.sidebar.setMinimumWidth(max(252, min(280, form_width + 6)))
        for combo in self.findChildren(QtWidgets.QComboBox):
            if not combo.property("styledOptions"):
                combo.setItemDelegate(QtWidgets.QStyledItemDelegate(combo))
                combo.setProperty("styledOptions", True)
            popup = combo.view().window()
            if popup is not self and popup.windowType() == QtCore.Qt.WindowType.Popup:
                popup.setProperty("comboPopup", True)
                popup.installEventFilter(self)
        icon_ink = "#354563" if light else "#c5cee0"
        for button, kind in self.terminal_icons:
            button.setIcon(plot_action_icon(kind, icon_ink))
        self.source_tree.setProperty("rowAccent", accent)
        self.source_tree.setProperty("rowBase", surface)
        self.source_tree.setStyleSheet(
            "QTreeWidget { border: none; background: transparent; selection-background-color: transparent; outline: none; }"
            "QTreeWidget::item { padding: 4px 2px; border: none; }"
            "QTreeWidget::item:selected, QTreeWidget::item:hover, QTreeWidget::branch:selected,"
            "QTreeWidget::branch:hover { background: transparent; }"
        )
        for card in self.findChildren(Component):
            card.frosted = theme != "classic"
            card.action_ink = "#253752" if light else "#cfd8dc"
            for button in card.header.findChildren(CardAction):
                kind = "close" if button is card.close_btn else "more"
                if button is card.max_btn:
                    kind = "restore" if getattr(card, "expanded", False) else "expand"
                button.setIcon(plot_action_icon(kind, card.action_ink))
            if card.view:
                card.view.apply_skin(SKINS[theme])
        for panel in self._all_panels():
            panel.apply_theme(theme)
        self.can_panel.apply_skin(SKINS[theme])
        accent, surface, edge, bg = SKINS[theme]
        ink = "#111827" if QtGui.QColor(accent).lightness() > 145 else "#ffffff"
        self.demo_btn.setStyleSheet(f"""
            QPushButton#demoLink {{ background:transparent; border:none; padding:3px 7px; font-size:9pt; }}
            QPushButton#demoLink:hover {{ color:{accent}; text-decoration:underline; }}
        """)
        self.record_btn.setStyleSheet(f"""
            QPushButton#captureAction {{ border-radius:5px; border:none; padding:0 8px; min-height:0; }}
            QPushButton#captureAction:hover {{ border-color:{accent}; }}
            QPushButton#captureAction[recording="true"] {{ background:{accent}; color:{ink}; font-weight:600; }}
            QPushButton#captureAction:pressed {{ padding-top:5px; padding-bottom:3px; }}
        """)
        self.connect_btn.setStyleSheet(f"""
            QPushButton#primary {{ border-radius:9px; background:{accent}; color:{ink}; padding:6px; }}
            QPushButton#primary:hover {{ border:2px solid {edge}; }}
            QPushButton#primary:disabled {{ background:{surface}; color:{edge}; }}
        """)

    # -------------------------------------------------------------- sources
    def _refresh_ports(self) -> None:
        current = self.port_combo.currentData()
        self.port_combo.blockSignals(True)
        self.port_combo.clear()
        try:
            ports = sorted(list_ports.comports(),
                           key=lambda port: tuple(int(part) if part.isdigit() else part.casefold()
                                                  for part in re.split(r"(\d+)", port.device)))
        except Exception:
            ports = []
        if not self.all_ports.isChecked():
            ports = [port for port in ports if port.device == self._remembered_port
                     or (port.vid is not None and port.pid is not None)]
        for p in ports:
            desc = p.description or ""
            if (p.vid, p.pid) == (0x34B7, 0x6877):
                desc = "DM USB2FDCAN"
            desc = re.sub(r"\s*\(" + re.escape(p.device) + r"\)$", "", desc, flags=re.IGNORECASE)
            self.port_combo.addItem(f"{p.device} — {desc}" if desc else p.device, p.device)
        idx = self.port_combo.findData(current) if current else -1
        if idx < 0 and self._remembered_port:
            self._select_port(self._remembered_port)
        elif idx >= 0:
            self.port_combo.setCurrentIndex(idx)
        elif self.port_combo.count():
            preferred = 0
            for i in range(self.port_combo.count()):
                text = self.port_combo.itemText(i).lower()
                if "usb 串行" in text or "usb serial" in text or "cdc" in text:
                    preferred = i
                    break
            self.port_combo.setCurrentIndex(preferred)
        if self.port_combo.count() == 0:
            self.port_combo.addItem(tr("未发现串口"), None)
        self.port_combo.blockSignals(False)
        self._update_port_state()

    def _remember_selected_port(self, _index):
        self._remembered_port = self.port_combo.currentData() or ""
        self._schedule_save()

    def _select_port(self, port: str) -> None:
        if not port:
            return
        self._remembered_port = port
        idx = self.port_combo.findData(port)
        if idx < 0:
            self.port_combo.addItem(port, port)
            idx = self.port_combo.count() - 1
        self.port_combo.setCurrentIndex(idx)

    def _clock_ui(self):
        idle = getattr(self, "worker", None) is None
        fw = self.protocol_combo.currentData() == "FireWater"
        self.clock_channel.setEnabled(idle and fw)
        self.sample_rate_spin.setEnabled(idle and not (fw and self.clock_channel.value()))

    def _update_port_state(self) -> None:
        self._refresh_connection_lamp(time.perf_counter())
        connected = self.worker is not None
        self.refresh_btn.setEnabled(not connected)
        self.port_combo.setEnabled(not connected)
        self.baud_combo.setEnabled(not connected)
        self.protocol_combo.setEnabled(not connected)
        self._clock_ui()
        self._update_baud_budget()
        self._update_csv_button()
        for w in (self.databits_combo, self.parity_combo, self.stopbits_combo, self.flow_combo):
            w.setEnabled(not connected)
        self.rx_pause_btn.setEnabled(connected)
        self.raw_pause_btn.setEnabled(connected)
        if not connected:
            for btn in (self.rx_pause_btn, self.raw_pause_btn):
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.setText(tr("停止接收"))
                btn.blockSignals(False)
        else:
            for btn in (self.rx_pause_btn, self.raw_pause_btn):
                btn.setText(tr("继续接收") if btn.isChecked() else tr("停止接收"))
        if connected and self.is_demo:
            self.connect_btn.setText(tr("连接"))
            self.connect_btn.setEnabled(False)
            self.demo_btn.setText(tr("停止演示"))
            self.demo_btn.setEnabled(True)
        elif connected:
            self.connect_btn.setText(tr("断开"))
            self.connect_btn.setEnabled(True)
            self.demo_btn.setText(tr("演示数据"))
            self.demo_btn.setEnabled(False)
        else:
            self.connect_btn.setText(tr("连接"))
            self.connect_btn.setEnabled(True)
            self.demo_btn.setText(tr("演示数据"))
            self.demo_btn.setEnabled(True)

    def _update_baud_budget(self) -> None:
        worker = self.worker
        channels = worker.frame_channels if isinstance(worker, SerialWorker) else self.channel_count
        try:
            baud = int(self.baud_combo.currentText())
        except ValueError:
            baud = 0
        if self.is_demo or self.protocol_combo.currentData() != "JustFloat" or baud <= 0 or not channels:
            self.budget_hint.hide()
            return
        bits_per_byte = (
            1 + int(self.databits_combo.currentText()) + (self.parity_combo.currentData() != "N")
            + float(self.stopbits_combo.currentData())
        )
        bits_per_frame = 4 * (channels + 1) * bits_per_byte
        capacity = baud / bits_per_frame
        if self.sample_rate_spin.value() > capacity:
            required = math.ceil(self.sample_rate_spin.value() * bits_per_frame)
            message = tr("{} 路需要至少 {:,} baud", "{} channels need at least {:,} baud").format(channels, required)
            color = "#f0bd66"
        else:
            message = tr("{} 路理论上限 {:,.0f} 帧/秒", "{} channels, maximum {:,.0f} frames/s").format(channels, capacity)
            color = "#7d8fa3"
        if message != self.budget_hint.text():
            self.budget_hint.setText(message)
            self.budget_hint.setStyleSheet(f"color:{color};")
        self.budget_hint.show()

    def _apply_config(self) -> None:
        for key in self._serial_format_controls():
            try:
                for combo, index in self._serial_format_indices({key: self.cfg[key]}).items():
                    combo.setCurrentIndex(index)
            except (KeyError, ValueError):
                continue
        baud = str(self.cfg.get("baud", "115200"))
        if baud:
            self.baud_combo.setCurrentText(baud)
        protocol = str(self.cfg.get("protocol", "JustFloat"))
        idx = self.protocol_combo.findData(protocol)
        if idx < 0:
            idx = self.protocol_combo.findText(protocol)
        if idx >= 0:
            self.protocol_combo.setCurrentIndex(idx)
        try:
            self.sample_rate_spin.setValue(int(self.cfg.get("sample_rate", 0)))
            self.clock_channel.setValue(int(self.cfg.get("clock_channel_ms", 0)))
        except (TypeError, ValueError):
            pass
        try:
            self.window_spin.setValue(float(self.cfg.get("window_s", 10)))
        except (TypeError, ValueError):
            pass
        try:
            self.history_spin.setValue(float(self.cfg.get("history_s", 120)))
        except (TypeError, ValueError):
            pass
        raw_mode = str(self.cfg.get("raw_mode", "HEX"))
        idx = self.raw_mode.findData(raw_mode)
        if idx < 0:
            idx = self.raw_mode.findText(raw_mode)
        if idx >= 0:
            self.raw_mode.setCurrentIndex(idx)
        self.raw_ts.setChecked(bool(self.cfg.get("raw_ts", False)))
        if hasattr(self, "snap_mode_combo"):
            si = self.snap_mode_combo.findData(self.snap_mode)
            self.snap_mode_combo.setCurrentIndex(max(0, si))
        self._select_port(str(self.cfg.get("port", "")))

    def _restore_geometry(self) -> None:
        try:
            geo = self.qsettings.value("geometry")
            if geo:
                self.restoreGeometry(geo)
        except Exception:
            pass
        screen = self.screen() or QtGui.QGuiApplication.primaryScreen()
        if screen and not self.isMaximized():
            area = screen.availableGeometry().adjusted(8, 28, -8, -8)
            self.resize(self.size().boundedTo(area.size()))
            self.move(max(area.left(), min(self.x(), area.right() - self.width())),
                      max(area.top(), min(self.y(), area.bottom() - self.height())))

    def toggle_connection(self) -> None:
        if self.worker is not None:
            self._stop_source()
        else:
            self._start_serial()

    def _start_serial(self) -> None:
        port = self.port_combo.currentData()
        if not port:
            QtWidgets.QMessageBox.warning(self, tr("没有串口"), tr("没有发现可用串口，请检查 USB 连接后点 ↻ 刷新。", "No serial ports found. Check USB and refresh the port list."))
            return

        desc = self.port_combo.currentText().lower()
        if "蓝牙" in desc or "bluetooth" in desc:
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle(tr("确认端口"))
            box.setText(
            tr("当前选择的是蓝牙串口。仍要尝试连接吗？",
               "The selected port uses Bluetooth. Connect anyway?")
            )
            yes = box.addButton(tr("继续连接", "Connect anyway"), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            box.addButton(tr("取消"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is not yes:
                return

        try:
            baud = int(str(self.baud_combo.currentText()).strip())
            if baud <= 0:
                raise ValueError
        except ValueError:
            QtWidgets.QMessageBox.warning(self, tr("波特率"), tr("波特率必须是正整数。"))
            return

        xonxoff, rtscts, dsrdtr = self.flow_combo.currentData()
        parity = self.parity_combo.currentData() or "N"
        stopbits = float(self.stopbits_combo.currentData() or 1)
        bytesize = int(self.databits_combo.currentText())

        # 关键：连接/重连不再清空历史，只把新数据追加到旧数据后面
        if self.channel_count != self.buffer.channels:
            self.channel_count = self.buffer.channels
            self._rebuild_channels(self.channel_count)
        last_ts = self.buffer.latest_ts()
        time_offset = (last_ts + 0.05) if last_ts is not None else 0.0

        proto = str(self.protocol_combo.currentData() or "JustFloat")
        raw_mode = "HEX" if proto in ("JustFloat", "RawData") else "ASCII"
        if self.raw_mode.currentData() == "FRAMES":
            raw_mode = "FRAMES"
        idx = self.raw_mode.findData(raw_mode)
        if idx >= 0:
            self.raw_mode.setCurrentIndex(idx)

        try:
            self.worker = SerialWorker(
                self.buffer, port, baud, proto,
                bytesize=bytesize, parity=parity, stopbits=stopbits,
                xonxoff=xonxoff, rtscts=rtscts, dsrdtr=dsrdtr,
                time_offset=time_offset, sample_rate=self.sample_rate_spin.value(),
                clock_channel=self.clock_channel.value(),
            )
            self.is_demo = False
            self._wire_source(self.worker)
            self.worker.start()
        except Exception as exc:
            self.worker = None
            self._update_port_state()
            QtWidgets.QMessageBox.warning(self, tr("串口错误"),
                                          tr("无法启动串口线程。{}", "Could not start serial worker. {}").format(exc))
            return
        self.last_frames = 0
        self.last_stat_t = time.perf_counter()
        keep = tr(" · 历史保留", " · history retained") if self.buffer.count > 0 else ""
        self.connected_text = tr("已连接 {} @ {}{}", "Connected {} @ {}{}").format(port, baud, keep)
        self.state_label.setText(self.connected_text)
        self._update_port_state()
        self._schedule_save()

    def _ack_clear(self, title: str, text: str, ok_text: str) -> bool:
        if self.buffer.count <= 0 and self.raw_total <= 0:
            return True
        return bool(message_panel(self, title, text, confirm=ok_text).exec())

    def _start_demo(self) -> None:
        self._stop_source()
        channels = max(18, self.buffer.channels)
        if channels != self.channel_count or len(self.rows) != channels:
            self._rebuild_channels(channels)
        last_ts = self.buffer.latest_ts()
        time_offset = last_ts + 0.05 if last_ts is not None else 0.0
        idx = self.raw_mode.findData("HEX")
        if idx >= 0:
            self.raw_mode.setCurrentIndex(idx)
        self.worker = DemoWorker(self.buffer, channels=18, rate=1000, time_offset=time_offset)
        self.is_demo = True
        self._wire_source(self.worker)
        self.worker.start()
        self.last_frames = 0
        self.last_stat_t = time.perf_counter()
        self.connected_text = tr("演示模式 · 18 路 · 1 kHz · JustFloat", "Demo · 18 channels · 1 kHz · JustFloat")
        self.state_label.setText(self.connected_text)
        self._update_port_state()
        self._schedule_save()

    def toggle_demo(self) -> None:
        if self.worker is not None and self.is_demo:
            self._stop_source()
        elif self.worker is None:
            if not self._ack_clear(
                tr("启动演示", "Start demo"),
                tr("启动演示会清空当前波形和原始数据历史。仍要启动吗？", "Starting demo clears the waveform history and raw data. Continue?"),
                tr("清空并启动", "Clear and start"),
            ):
                return
            self._start_demo()

    def _wire_source(self, source: BaseSource) -> None:
        source.stream = self.data_bus.streams["serial"]
        source.error.connect(self._on_source_error)
        source.send_error.connect(self._on_send_error)
        source.finished.connect(self._on_source_finished)
        source.channels_changed.connect(self._on_channels_changed)

    def _disarm_cards(self):
        for ws in getattr(self, "workspaces", []):
            for card in ws["panels"]:
                if isinstance(card, Component) and card.arm:
                    card.arm.setChecked(False)

    def changeEvent(self, event):
        if event.type() == QtCore.QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._disarm_cards()
        super().changeEvent(event)

    def _stop_source(self) -> None:
        self._disarm_cards()
        w = self.worker
        self._revoke_ai_commands()
        self.worker = None
        self.is_demo = False
        self.raw_paused = False
        if w is not None:
            try:
                w.stop()
            except Exception:
                pass
            if not w.wait(2500):
                try:
                    w.terminate()
                    w.wait(1000)
                except Exception:
                    pass
            try:
                w.deleteLater()
            except Exception:
                pass
        self._collect_terminal_tx(w)
        self._finish_recording()
        if w is not None and not self._closing:
            self._checkpoint_history()
        self._update_port_state()
        if self.buffer.count > 0 or self.raw_total > 0:
            self.state_label.setText(tr("已断开 · 历史保留"))
        else:
            self.state_label.setText(tr("未连接"))
        # 保留 RX/TX/帧数，避免看起来像“数据被清空”
        self.receive_rate.setText(tr("0 帧/秒"))

    def _on_source_finished(self) -> None:
        w = self.sender()
        if w is self.worker:
            self._collect_terminal_tx(w)
            self._revoke_ai_commands()
            self.worker = None
            self.is_demo = False
            self.raw_paused = False
            self._finish_recording()
            self._update_port_state()
            if self.buffer.count > 0 or self.raw_total > 0:
                self.state_label.setText(tr("已断开 · 历史保留"))
            else:
                self.state_label.setText(tr("未连接"))
            self.receive_rate.setText(tr("0 帧/秒"))
            try:
                w.deleteLater()
            except Exception:
                pass

    def _on_source_error(self, message: str) -> None:
        if self.sender() is not self.worker:
            return
        # 先安全停掉线程，再弹窗；避免线程对象在运行中被回收导致闪退
        self._stop_source()
        QtWidgets.QMessageBox.warning(self, tr("串口错误"), message)

    def _on_send_error(self, message: str) -> None:
        if self.sender() is self.worker:
            self.statusBar().showMessage(message, 6000)

    # ------------------------------------------------------------- channels
    def _on_channels_changed(self, channels: int) -> None:
        if self.sender() is not self.worker:
            return
        old = self.channel_count
        channels = self.buffer.channels
        self._rebuild_channels(channels)
        if old <= 1 and channels > 1:
            # 第一次收到多通道数据时，把默认的“只显示通道1”扩展成前 4 路
            for panel in self._all_panels():
                if panel.channel_indices == {0}:
                    panel.select_channels(range(min(4, channels)))
        self._schedule_save()

    def _rebuild_channels(self, channels: int) -> None:
        channels = max(1, min(int(channels), MAX_CHANNELS))
        self.channel_count = channels
        self._rebuild_channel_rows(channels)
        for panel in self._all_panels():
            panel.set_channels(channels, self.channel_names, self._channel_colors(), self.channel_visible)

    def _on_rename(self, index: int, name: str) -> None:
        if 0 <= index < MAX_CHANNELS:
            self.channel_names[index] = name
            for panel in self._all_panels():
                panel.update_channel_name(index, name)
            self._schedule_save()

    def pick_channel_color(self, initial, parent=None):
        dialog = QtWidgets.QDialog(parent or self)
        dialog.setObjectName("channelColorPicker")
        dialog.setWindowTitle(tr("选择通道颜色", "Choose channel color"))
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel(tr("预设颜色", "Color presets")))
        grid = QtWidgets.QGridLayout()
        field = QtWidgets.QLineEdit(initial)
        field.setPlaceholderText("#RRGGBB")
        field.setMaxLength(32)
        field.setObjectName("colorHex")
        swatches = []
        preview = QtWidgets.QLabel()
        preview.setFixedSize(30, 22)
        for n, preset in enumerate(COLORS):
            button = QtWidgets.QToolButton()
            button.setFixedSize(28, 24)
            button.setCheckable(True)
            ink = "#16181d" if QtGui.QColor(preset).lightness() > 145 else "#ffffff"
            button.setStyleSheet(
                f"QToolButton {{background:{preset};color:{ink};padding:0;border:1px solid transparent;border-radius:4px;}}"
                f"QToolButton:hover,QToolButton:checked {{border:2px solid {ink};}}")
            swatches.append(button)
            button.setToolTip(preset)
            button.setAccessibleName(preset)
            button.clicked.connect(lambda _, value=preset: select_preset(value))
            grid.addWidget(button, n // 8, n % 8)
        layout.addLayout(grid)
        form = QtWidgets.QHBoxLayout()
        form.addWidget(QtWidgets.QLabel(tr("自定义颜色", "Custom color")))
        form.addWidget(field)
        form.addWidget(preview)
        layout.addLayout(form)
        buttons = QtWidgets.QDialogButtonBox()
        apply_color = buttons.addButton(tr("确定", "OK"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(tr("取消", "Cancel"), QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def select_preset(value):
            if field.text() == value:
                update_preview(value)
            else:
                field.setText(value)

        def update_preview(value):
            value = value.strip()
            valid = re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None
            for button, preset in zip(swatches, COLORS):
                selected = preset.lower() == value.lower()
                if button.isChecked() != selected:
                    button.setChecked(selected)
                button.setText("✓" if selected else "")
            apply_color.setEnabled(valid)
            preview.setStyleSheet(f"background-color: {value}" if valid else "")

        field.textChanged.connect(update_preview)
        update_preview(field.text())
        accepted = dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
        color = QtGui.QColor(field.text().strip()) if accepted and apply_color.isEnabled() else QtGui.QColor()
        dialog.deleteLater()
        return color

    def _choose_channel_color(self, index):
        color = self.pick_channel_color(self.channel_palette[index])
        if not color.isValid() or color == QtGui.QColor(self.channel_palette[index]):
            return
        name = color.name()
        self.channel_palette[index] = name
        if index < len(self.rows):
            self.rows[index].color = name
            self.rows[index].set_visible_style(self.channel_visible[index])
        for panel in self._all_panels():
            if index >= len(panel.channel_colors):
                continue
            panel.channel_colors[index] = name
            curve = panel.curves.get(index)
            if curve is not None:
                pen = QtGui.QPen(curve.opts["pen"])
                pen.setColor(color)
                curve.setPen(pen)
            if index in panel.readout_items:
                panel.readout_items[index].setColor(color)
            if index in panel.bar_channels:
                panel._bar_render_key = None
            if panel.single_points.isVisible():
                panel._display_ts = None
        self._update_plots_from_buffer()
        self._schedule_save()

    def _on_visibility(self, index: int, visible: bool) -> None:
        if 0 <= index < MAX_CHANNELS:
            self.channel_visible[index] = bool(visible)
            if 0 <= index < len(self.rows):
                self.rows[index].set_visible_style(bool(visible))
            self._schedule_save()

    def _reset_names(self) -> None:
        for i in range(MAX_CHANNELS):
            self.channel_names[i] = tr("通道{}", "Channel {}").format(i + 1)
        for row in self.rows:
            row.set_name(self.channel_names[row.index])
        for panel in self._all_panels():
            for i in range(MAX_CHANNELS):
                panel.update_channel_name(i, self.channel_names[i])
        self._schedule_save()

    # ----------------------------------------------------------------- data
    def _on_rx_pause(self, checked: bool) -> None:
        self._set_pause(checked)

    def _set_pause(self, checked: bool) -> None:
        w = self.worker
        if w is None:
            for btn in (self.rx_pause_btn, self.raw_pause_btn):
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.setText(tr("停止接收"))
                btn.blockSignals(False)
            self.raw_paused = False
            return
        try:
            w.set_paused(checked)
        except Exception:
            return
        self.raw_paused = bool(checked)
        for btn in (self.rx_pause_btn, self.raw_pause_btn):
            btn.blockSignals(True)
            btn.setChecked(bool(checked))
            btn.setText(tr("继续接收") if checked else tr("停止接收"))
            btn.blockSignals(False)
        if checked:
            self.state_label.setText(tr("已停止接收 · 串口保持连接", "Reception paused · port open"))
        else:
            self.state_label.setText(self.connected_text)
            dropped = int(getattr(w, "dropped_frames", 0))
            if dropped:
                self.statusBar().showMessage(tr("已恢复接收，暂停期间丢弃 {} 帧",
                                                "Reception resumed. Dropped {} frames while paused.").format(dropped), 5000)

    def _on_pause(self, checked: bool) -> None:
        self.plot_paused = checked
        self.pause_btn.setText(tr("继续刷新") if checked else tr("冻结画面"))

    def _clear_data(self) -> None:
        if not self._ack_clear(
            "清空历史",
            "清空会删除当前所有波形历史和原始数据，且无法恢复。\n\n"
            "确定要清空吗？",
            tr("清空"),
        ):
            return
        self.buffer.reset(self.channel_count)
        self.data_bus.streams["serial"].clear()
        self._reset_data()
        if not self._config_error:
            self._remove_history_file()

    def _reset_data(self) -> None:
        self.scope.reset()
        self.analysis_range = None
        self.analysis_jump.hide()
        self.plot_snapshots.clear()
        self._clear_raw_memory()
        for ws in self.workspaces:
            for card in ws["panels"]:
                if isinstance(card, Component):
                    card.reset()
        for panel in self._all_panels():
            panel.clear_data()
        for row in self.rows:
            row.set_value(float("nan"))
        self.last_frames = 0
        self.last_stat_t = time.perf_counter()
        self.fps = 0.0

    def _clear_raw_memory(self) -> None:
        self.raw_segments.clear()
        self.terminal_tx.clear()
        if self.read_api is not None:
            self.read_api.raw_segments = ()
        self.raw_total = 0
        self._raw_display_key = None
        self.raw_edit.clear()
        self.raw_info.setText("0 B")

    def _open_find(self):
        self.find_bar.show()
        self.terminal_search.show()
        self.terminal_search.setFocus()
        self.terminal_search.selectAll()

    def _close_find(self):
        self.terminal_search.hide()
        self.find_bar.hide()
        self.raw_edit.setFocus()
        self._update_raw_view()
        self.raw_edit.verticalScrollBar().setValue(self.raw_edit.verticalScrollBar().maximum())

    def _find_next(self):
        query = self.terminal_search.text()
        if query and not self.raw_edit.find(query):
            self.raw_edit.moveCursor(QtGui.QTextCursor.MoveOperation.Start)
            if not self.raw_edit.find(query):
                self.statusBar().showMessage(tr("未找到匹配内容", "No match"), 2000)

    def _update_raw_view(self) -> None:
        if not self.terminal_search.isHidden():
            return
        if not self.raw_segments and not self.terminal_tx:
            return
        mode = self.raw_mode.currentData()
        if mode == "FRAMES":
            protocol = "JustFloat" if self.is_demo else self.protocol_combo.currentData()
            mode = {"JustFloat":"BINARY_FRAME","FireWater":"TEXT_FRAME"}.get(protocol,"HEX")
        timestamps = self.raw_ts.isChecked()
        last_rx = self.raw_segments[-1] if self.raw_segments else None
        last_tx = self.terminal_tx[-1] if self.terminal_tx else None
        previous = self._raw_display_key
        if (previous is not None and previous[0] is last_rx and previous[1] is last_tx
                and previous[2:] == (mode, timestamps, self.raw_total)):
            return
        self._raw_display_key = (last_rx, last_tx, mode, timestamps, self.raw_total)
        received = ((ts, "RX", data) for ts, data in reversed(self.raw_segments))
        batches = merge(received, reversed(self.terminal_tx), key=lambda batch: batch[0], reverse=True)
        selected = []
        remaining = RAW_DISPLAY_BYTES
        for ts, direction, chunk in batches:
            selected.append((ts, direction, chunk[-remaining:]))
            remaining -= min(len(chunk), remaining)
            if not remaining:
                break
        parts = []
        batches = reversed(selected)
        if mode in ("BINARY_FRAME", "TEXT_FRAME"):
            limit_cut = sum(len(chunk) for _, direction, chunk in selected if direction=="RX") < self.raw_total
            batches = terminal_frames(batches, JF_TAIL if mode=="BINARY_FRAME" else b"\n", limit_cut)
        elif mode != "HEX":
            batches = terminal_lines(batches)
        for ts, direction, chunk in batches:
            prefix = f"[{direction}] "
            if timestamps:
                prefix = time.strftime("[%H:%M:%S", time.localtime(ts)) + f".{int(ts*1000)%1000:03d}] " + prefix
            if mode == "BINARY_FRAME":
                parts.append(prefix + chunk.hex(" ").upper())
            elif mode == "HEX":
                lines = [chunk[i:i + 16].hex(" ").upper() for i in range(0, len(chunk), 16)]
                parts.append(prefix + ("\n" + " " * len(prefix)).join(lines))
            else:
                value = chunk.decode("utf-8", "replace")
                parts.append(prefix + "".join(c if c in "\n\r\t" or ord(c) >= 32 else "·" for c in value))
        text = "\n".join(parts)
        sb = self.raw_edit.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.raw_edit.setPlainText(text)
        if at_bottom:
            sb.setValue(sb.maximum())
        self.raw_info.setText(fmt_bytes(self.raw_total))

    def _on_raw_pause(self, checked: bool) -> None:
        self._set_pause(checked)

    def _clear_raw(self) -> None:
        self._clear_raw_memory()

    def _copy_raw(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.raw_edit.toPlainText())

    # ---------------------------------------------------------------- send
    def _send_data(self) -> None:
        text = self.send_edit.toPlainText()
        if not text.strip():
            return
        try:
            data = encode_payload(
                text, self.send_hex.isChecked(), self.send_history.ending, self.send_escapes.isChecked()
            )
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, tr("发送内容"), str(exc))
            return

        item = self.send_history.capture()
        def completed(status, written):
            if status == "sent" and written == len(data):
                self.send_history.delivered.emit(item)
        self._queue_send(data, completed=completed)

    def _load_command(self, item):
        self.send_edit.setPlainText(item["text"])
        self.send_hex.setChecked(item["hex"])
        self.send_escapes.setChecked(item.get("escapes", False))
        self.send_history.ending = item["ending"]
        self.send_history.label()
        if self.workbench_tabs.currentIndex() != 0:
            self.workbench_tabs.setCurrentIndex(0)
        self.bottom_tabs.setCurrentIndex(self.send_tab)
        self.bottom_tabs.show()

    def _queue_send(self, data, *, completed=None):
        if not data:
            return
        w = self.worker
        if not isinstance(w, SerialWorker):
            QtWidgets.QMessageBox.information(self, tr("串口不可用"), tr("请先连接真实串口后再发送。"))
            return
        if not w.send(data, completed=completed):
            self.statusBar().showMessage(tr("发送请求未入队，串口尚未打开或发送队列已满"), 6000)

    def _update_csv_button(self) -> None:
        job = self.csv_job
        active = job is not None and job.snapshot is None and not job.stopping.is_set()
        if self.record_btn.property("recording") != active:
            self.record_btn.setProperty("recording", active)
            self.record_btn.style().unpolish(self.record_btn)
            self.record_btn.style().polish(self.record_btn)
        if job is not None:
            recording = job.snapshot is None and not job.stopping.is_set()
            self.record_btn.setText(tr("■  停止并保存", "■  Stop & save") if recording else tr("正在导出 CSV…"))
            self.record_btn.setEnabled(recording)
        else:
            self.record_btn.setText("○ CSV")
            w = self.worker
            self.record_btn.setEnabled(w is not None and not (
                isinstance(w, SerialWorker) and isinstance(w.parser, RawParser)
            ))

    def _csv_path(self, title: str) -> str:
        default = time.strftime("infinilog-%Y%m%d-%H%M%S.csv")
        dialog = QtWidgets.QFileDialog(self, title, default, "CSV (*.csv)")
        dialog.setAcceptMode(QtWidgets.QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix("csv")
        return dialog.selectedFiles()[0] if dialog.exec() else ""

    def _toggle_recording(self) -> None:
        if self.csv_job is not None:
            self._finish_recording()
            return
        w = self.worker
        if w is None:
            return
        path = self._csv_path(tr("选择 CSV 路径 · 确认后开始录制", "Choose CSV destination to start recording"))
        if path and w is self.worker and self.csv_job is None:
            self._begin_csv(path, w)

    def _begin_csv(self, path, w):
        job = CsvExport(path, tuple(self.channel_names), compact=True, recovery_dir=Path(self.config_path).parent / ".recordings")
        self.csv_job = job
        job.start()
        w.recorder = job
        self._update_csv_button()
        self.statusBar().showMessage(tr("正在录制波形"), 4000)

    def _finish_recording(self) -> None:
        job = self.csv_job
        if job is not None and job.snapshot is None:
            if self.worker is not None:
                self.worker.recorder = None
            job.finish()
            self._update_csv_button()

    def _export_region(self, panel: PlotPanel) -> None:
        if self.csv_job is not None:
            self.statusBar().showMessage(tr("请先完成当前 CSV 任务"), 4000)
            return
        if not panel.region.isVisible():
            self.statusBar().showMessage(tr("请先显示时间段选区并拖动两端"), 4000)
            return
        t0, t1 = panel.region.getRegion()
        self._export_snapshot(t0, t1, tr("导出时间段选区"))

    def _export_history_csv(self):
        self._export_snapshot(-math.inf, math.inf, tr("导出缓冲数据 CSV", "Export buffered CSV"))

    def _export_snapshot(self, t0, t1, title):
        if self.csv_job is not None:
            self.statusBar().showMessage(tr("请先完成当前 CSV 任务"), 4000)
            return
        path = self._csv_path(title)
        if not path or self.csv_job is not None:
            return
        ts, data = self.data_bus.read("serial", t0, t1)
        if ts is None:
            self.statusBar().showMessage(tr("选区内没有历史数据"), 4000)
            return
        self.csv_job = CsvExport(path, tuple(self.channel_names[:data.shape[0]]), (ts, data))
        self.csv_job.start()
        self._update_csv_button()

    def _poll_csv(self) -> None:
        job = self.csv_job
        if job is None:
            return
        if job.is_alive():
            if job.snapshot is None and not job.stopping.is_set() and getattr(self, "_csv_tick", 0) < time.monotonic():
                self._csv_tick = time.monotonic() + .5
                self.record_btn.setText(tr("■  停止并保存 · {:,} 帧", "■  Stop & save · {:,} frames").format(job.rows))
            if job.warning and job.warning != getattr(self, "_csv_warning", ""):
                self.statusBar().showMessage(job.warning, 15000)
            self._csv_warning = job.warning
            return
        self._csv_warning = ""
        if self.worker is not None and self.worker.recorder is job:
            self.worker.recorder = None
        self.csv_job = None
        self._update_csv_button()
        if job.error:
            partial = f"\n已写数据保留于 {job.partial_path}" if job.partial_path else ""
            QtWidgets.QMessageBox.warning(self, tr("CSV 导出失败"), job.error + partial)
        else:
            self.statusBar().showMessage(tr("已导出 {:,} 帧 · {}", "Exported {:,} frames · {}").format(job.rows, job.path), 10000)

    # ---------------------------------------------------------------- tick
    def _tick(self) -> None:
        try:
            self._poll_csv()
            self._tick_impl()
            self._tick_error = False
        except Exception:
            if not self._tick_error:
                self._tick_error = True
                write_crash("Plot refresh", sys.exc_info())
                self.statusBar().showMessage(tr("绘图更新异常，已记录到 infinilog_crash.log", "Plot update failed. See infinilog_crash.log."), 5000)

    def _reset_follow_widths(self) -> None:
        for panel in self._all_panels():
            panel.follow_width = None

    def _update_plots_from_buffer(self) -> None:
        previous = self._syncing_x
        self._syncing_x = True
        try:
            self._render_buffer()
        finally:
            self._syncing_x = previous

    def _render_buffer(self) -> None:
        last_ts, last_values = self.data_bus.read("latest")
        if not self._timed_draw or time.perf_counter() >= self._next_readouts:
            self._refresh_latest_rows(time.perf_counter(), last_values)
        if self.plot_paused:
            return
        ws = self._active_ws()
        cards = [card for card in ws["panels"] if isinstance(card, Component) and card.isVisible()] if ws else []
        # Under sustained pressure alternate the 3D and curve repaints instead
        # of scheduling both expensive paint paths in the same event turn.
        split = (self._timed_draw and cards and time.perf_counter() < self._busy_until
                 and any(panel.isVisible() for panel in self.panels))
        self._draw_components_next = bool(split and not self._draw_components_next)
        for card in cards:
            if not split or self._draw_components_next or card.arm is not None:
                card.refresh(last_ts,last_values,self.buffer,self.worker)
        if self._draw_components_next:
            self._drawn_plots = 0
            return
        serial_edge = last_ts
        serial_start = self.buffer.oldest_ts()
        if serial_start is None and not self.scope.motors:
            self._drawn_plots = 0
            for panel in self.panels:
                for curve in panel.extra:
                    if curve.getData()[1] is not None:
                        curve.clear()
                panel.extra_cache.clear()
                panel.time_slider.sync((0.0, 0.0), (0.0, 0.0))
            return
        window = float(self.window_spin.value())
        history = float(self.history_spin.value())
        snapshots = {}
        # Only combine channel reads for panels with the same viewport and point budget.
        groups = {}
        views = []
        panels = [panel for panel in self.panels if panel.isVisible()]
        if self._timed_draw and len(panels) > 1 and not self.sync_x:
            # QWidget paint events run after the timer callback. Include their
            # measured cost, not just the time spent preparing curve arrays.
            cost = max(panel.plot.paint_cost for panel in panels) + self._last_plot_cost
            budget = min(.024, .8 / self.refresh_rate)
            count = min(len(panels), max(1, int(budget / max(cost, .0001))))
            if time.perf_counter() < self._busy_until:
                count = 1
            start = self._draw_cursor % len(panels)
            self._draw_cursor = (start + count) % len(panels)
            if count < len(panels):
                panels = (panels[start:] + panels[:start])[:count]
        self._drawn_plots = len(panels)
        for panel in panels:
            panel._update_bar_controls(self.channel_visible)
            spans = self.scope.bounds(panel)
            if serial_start is not None and serial_edge is not None:
                spans.append((serial_start,serial_edge))
            if not spans:
                for curve in panel.extra:
                    if curve.getData()[1] is not None:
                        curve.clear()
                panel.extra_cache.clear()
                panel.time_slider.sync((0.,0.), (0.,0.))
                continue
            last_ts = max(b for a,b in spans)
            oldest_ts = min(a for a,b in spans)
            panel._live_edge = last_ts
            bounds = (last_ts - history, last_ts)
            if panel.follow.isChecked():
                t1 = last_ts
                span = panel.follow_width or min(window, history)
                t0 = t1 - span
                if tuple(panel.plot.viewRange()[0]) != (t0, t1):
                    panel.plot.setXRange(t0, t1, padding=0)
            else:
                x0, x1 = panel.plot.viewRange()[0]
                panel.time_slider.sync(bounds, (x0, x1), oldest_ts)
                t1 = min(float(x1), last_ts)
                t0 = float(x0)
                if t1 < t0:
                    panel.extra_cache.clear()
                    for curve in panel.extra:
                        curve.clear()
                    panel.clear_data(reset_slider=False)
                    continue
            viewport = panel.plot.viewport()
            pixels = round(panel.plot.getViewBox().width() * viewport.devicePixelRatioF())
            if pixels < 1:
                pixels = round(viewport.width() * viewport.devicePixelRatioF())
            selected = {i for i in panel.line_channels if last_values is not None and i < len(last_values) and self.channel_visible[i]}
            plotted_channels = len(selected)+len(panel.sources)
            point_budget = max(240, 12000 // max(1, plotted_channels))
            density = 2 if viewport.height() < 100 else 3
            max_points = max(240, min(point_budget, 128 * max(1, pixels * density // 128)))
            t0 = max(t0, oldest_ts)
            group = (t0, t1, max_points)
            groups.setdefault(group, set()).update(selected)
            views.append((panel, group, oldest_ts))

        for panel, (t0, t1, max_points), oldest_ts in views:
            channels = tuple(sorted(groups[t0, t1, max_points]))
            rows = {channel: i for i, channel in enumerate(channels)}
            key = (t0, t1, max_points, channels)
            if key not in snapshots:
                if key in self.plot_snapshots:
                    snapshots[key] = self.plot_snapshots[key]
                else:
                    if channels:
                        ts, data = self.data_bus.read("serial", t0, t1, channels=channels)
                        drawing = display_samples(self.buffer, t0, t1, channels, ts, data, max_points)
                        # Copy one real column so a sampled plot never pins the full input.
                        endpoint = data[:, -1:].copy() if data is not None else np.empty((0, 0))
                        snapshots[key] = (drawing, endpoint)
                    else:
                        snapshots[key] = (None, None)
            drawing, endpoint = snapshots[key]
            if drawing is not None:
                panel.update_data(*drawing, self.channel_visible, latest_ts=panel._live_edge, channel_rows=rows, endpoint=endpoint)
            if panel.bar_channels or panel._has_math_bars():
                sample = self.buffer.nearest_sample(t1, t0, t1) if t1 != serial_edge else (serial_edge, last_values)
                values = sample[1] if sample is not None else None
                if values is not None:
                    panel.update_bars(values, self.channel_visible, tuple(panel.plot.viewRange()[0]))
                elif drawing is not None:
                    panel.update_bars([], self.channel_visible, tuple(panel.plot.viewRange()[0]))
                elif panel._display_ts is not None or panel._bar_render_key is not None:
                    panel.clear_data(reset_slider=False)
            elif drawing is None and panel._display_ts is not None:
                panel.clear_data(reset_slider=False)
            if panel.sources:
                scope_tools.render(self,panel,t0,t1,max_points)
                if panel.readout.isChecked():
                    panel._update_math_readings(t0, t1, panel.cross_v.value() if panel._column_active() else None)
            panel.update_auto_y()
            # Apply the range transform before Qt starts painting. Deferring
            # this until prepareForPaint can invalidate the same scene again.
            panel.plot.getViewBox().updateMatrix()
            panel.time_slider.sync((panel._live_edge-history,panel._live_edge), tuple(panel.plot.viewRange()[0]),
                                   oldest_ts)
        self.plot_snapshots = snapshots

    def _refresh_latest_rows(self, now, last_values):
        self._next_readouts = now + (.18 if now < self._busy_until else .08)
        for i, row in enumerate(self.rows):
            value = float(last_values[i]) if last_values is not None and i < len(last_values) else float("nan")
            row.set_value(value)

    def _refresh_connection_lamp(self, now):
        worker = self.worker
        if worker is not self._lamp_source:
            self._lamp_source = worker
            self._lamp_bytes = 0
            self._lamp_opened = None
            self._lamp_last_rx = None
        if worker is None:
            state, bright, label = "off", False, tr("未连接")
        elif isinstance(worker, SerialWorker) and not (worker.ser and worker.ser.is_open):
            state, bright, label = "opening", int(now * 6) % 2 == 0, tr("正在开启串口", "Opening port")
        else:
            if self._lamp_opened is None:
                self._lamp_opened = now
            if worker.rx_bytes != self._lamp_bytes:
                self._lamp_bytes = worker.rx_bytes
                self._lamp_last_rx = now
            if self._lamp_last_rx is not None and now - self._lamp_last_rx < 0.7:
                state, bright, label = "receiving", int(now * 10) % 2 == 0, tr("正在收到数据", "Receiving data")
            elif now - self._lamp_opened < 0.7:
                state, bright, label = "opening", True, tr("串口已开启", "Port open")
            else:
                state, bright, label = "waiting", int(now * 2) % 2 == 0, tr("尚未收到新数据", "Waiting for data")
        self.connection_lamp.show_state(state, bright, label)
        if hasattr(self, "quick_connect"):
            action = (tr("停止演示") if self.is_demo else tr("断开")) if worker else tr("连接")
            can = self.can_panel
            can_state = "off"
            if can.mounted and can.opened:
                can_state = "receiving" if can.load else "waiting"
            if worker and self.is_demo:
                state, label = "demo", tr("演示数据", "Demo")
            self.quick_connect.show_state(state, bright, label, action, can_state,
                                          self.workbench_tabs.currentIndex() == 1, can.mounted)

    def _collect_terminal_tx(self, worker):
        if isinstance(worker, SerialWorker):
            with worker.raw_lock:
                self.terminal_tx.extend(worker.tx_log)
                worker.tx_log.clear()

    def _tick_impl(self) -> None:
        now = time.perf_counter()
        interval = self.timer.interval() / 1000
        if self._last_refresh_tick and now - self._last_refresh_tick > max(.060, interval * 1.5):
            self._busy_until = now + 1.0
        if self._last_refresh_tick and now - self._last_refresh_tick > max(.09, interval * 2):
            # An overdue timer can otherwise trigger another full repaint
            # immediately. Leave room for input and service data every tick.
            self._slow_paint_until = now + 2.0
        self._last_refresh_tick = now
        slow = now < self._slow_paint_until
        self._refresh_connection_lamp(now)
        self.scope.update()
        if not self.isMinimized() and self.right_sidebar.isVisible() and (self.stack_sources or self.data_tabs.currentIndex()==1) and now >= getattr(self,"_source_refresh",0):
            self.source_tree.refresh()
            self._source_refresh = now + (.35 if now < self._busy_until else .2)
        if getattr(self,"scope_result",""):
            self.statusBar().showMessage(self.scope_result,7000)
            self.scope_result = ""
        self._poll_ai()
        w = self.worker
        terminal_repaint = False
        if w is not None:
            self._collect_terminal_tx(w)
            chunks = w.drain_raw()
            if chunks and not self.raw_paused:
                for ts, chunk in chunks:
                    self.raw_segments.append((float(ts), chunk))
                    self.raw_total += len(chunk)
                while self.raw_total > RAW_BUFFER_LIMIT and self.raw_segments:
                    _, old = self.raw_segments.popleft()
                    self.raw_total -= len(old)
                if self.read_api is not None:
                    self.read_api.raw_segments = tuple(self.raw_segments)
            if now - self.last_stat_t >= 1.0:
                dt = now - self.last_stat_t
                self.fps = (w.frames - self.last_frames) / dt if dt > 0 else 0.0
                self.last_stat_t = now
                self.last_frames = w.frames
                self.receive_rate.setText(tr("{:.0f} 帧/秒", "{:.0f} frames/s").format(self.fps))
                self.rx_label.setText(tr("接收 {}", "RX {}").format(fmt_bytes(w.rx_bytes)))
                self.tx_label.setText(tr("发送 {}", "TX {}").format(fmt_bytes(w.tx_bytes)))
                self.frame_label.setText(tr("帧 {}", "Frames {}").format(w.frames))
                resync = int(getattr(getattr(w, "parser", None), "resyncs", 0))
                self.drop_label.setText(tr("重同步 {}", "Resync {}").format(resync))
                self._update_baud_budget()

            raw_interval = .65 if slow else (.4 if now < self._busy_until else .2)
            if now - self._last_raw_update >= raw_interval:
                self._last_raw_update = now
                if not self.isMinimized() and getattr(self, "raw_page", None) is not None and self.raw_page.isVisible():
                    old_key = self._raw_display_key
                    self._update_raw_view()
                    terminal_repaint = self._raw_display_key is not old_key
        if now >= self._next_readouts and self.right_sidebar.isVisible():
            self._refresh_latest_rows(now, self.data_bus.read("latest")[1])
        if now >= self._next_checkpoint:
            self._next_checkpoint = now + 15.0
            self._checkpoint_history()
        # Avoid invalidating the text document and the full plot area in
        # the same paint pass when the event loop is already behind.
        if terminal_repaint and now < self._busy_until and now - self._next_draw < .12:
            return
        if self.center_pages.currentIndex() != 0 or self.plot_pages.currentIndex() or self._page_settle.isActive() or self.isMinimized():
            return
        if now >= self._next_draw:
            started = time.perf_counter()
            self._timed_draw = bool(w is not None and not self.plot_paused)
            try:
                self._update_plots_from_buffer()
            finally:
                self._timed_draw = False
            finished = time.perf_counter()
            if self._drawn_plots and w is not None and not self.plot_paused:
                self._awaiting_plot_paint = True
            if self._drawn_plots:
                per_plot = (finished - started) / self._drawn_plots
                self._last_plot_cost = .8 * self._last_plot_cost + .2 * min(per_plot, .2)
            # Leave a turn for the event loop after expensive view updates.
            self.draw_ms.append((finished - started) * 1000)
            # Make room for input, logging and timers during sustained slow
            # paints. Never change source or recording rates.
            # The timer and deferred paint already pace the next frame. Only
            # reserve extra idle time when preparation exhausts its budget.
            delay = min(.12, max(0., finished - started - interval) * .75)
            if self.worker and now < self._busy_until:
                # Don't turn one late tick into a multi-second low-FPS lock.
                delay = max(delay, min(.06, interval) if slow else .003)
            self._next_draw = finished + delay

    # ------------------------------------------------------------- config
    def _load_history_file(self) -> None:
        if self._config_error or not self.save_history_enabled:
            return
        candidates = [path for path in (self.history_path, self.history_path + ".recovery.npz",
                                       self.history_path + ".bak.npz") if os.path.isfile(path)]
        for path in sorted(candidates, key=os.path.getmtime, reverse=True):
            try:
                with np.load(path, allow_pickle=False) as archive:
                    ts, data = archive["ts"], archive["data"]
                if ts.ndim != 1 or data.ndim != 2 or not len(ts) or data.shape[1] != len(ts):
                    continue
                ch = min(data.shape[0], MAX_CHANNELS)
                if not ch:
                    continue
                self.channel_count = max(ch, self.channel_count)
                self.buffer.reset(self.channel_count)
                self.data_bus.streams["serial"].clear()
                self.buffer.load(ts, data)
                self._history_loaded = True
                return
            except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
                continue

    def _checkpoint_history(self):
        if self._config_error or not self.save_history_enabled or self._skip_history_on_close:
            return
        if self._checkpoint_thread is not None and self._checkpoint_thread.is_alive():
            return
        latest = self.buffer.latest_ts()
        if latest is None or latest == self._checkpoint_ts:
            return
        self._checkpoint_ts = latest
        generation = self._checkpoint_generation
        path = self.history_path + ".recovery.npz"

        def checkpoint():
            try:
                timestamps, frames = self.buffer.export()
                if timestamps is None:
                    return
                self._write_history_temp(path + ".tmp.npz", timestamps, frames)
                with self._checkpoint_lock:
                    if generation == self._checkpoint_generation:
                        os.replace(path + ".tmp.npz", path)
            except Exception:
                with self._checkpoint_lock:
                    if generation == self._checkpoint_generation:
                        self._checkpoint_ts = None
                write_crash("History checkpoint", sys.exc_info())
            finally:
                try:
                    Path(path + ".tmp.npz").unlink(missing_ok=True)
                except OSError:
                    pass

        self._checkpoint_thread = threading.Thread(target=checkpoint, daemon=True, name="history-checkpoint")
        self._checkpoint_thread.start()

    @staticmethod
    def _write_history_temp(path, timestamps, frames):
        with open(path, "wb") as stream:
            np.savez(stream, ts=timestamps, data=frames)
            stream.flush()
            os.fsync(stream.fileno())

    def _save_history(self) -> bool:
        if self._config_error or not self.save_history_enabled or self._skip_history_on_close:
            return True
        ts, data = self.buffer.export()
        try:
            if ts is None or data is None or data.size == 0:
                return True
            if os.path.isfile(self.history_path):
                try:
                    shutil.copy2(self.history_path, self.history_path + ".bak.npz")
                except Exception:
                    pass
            tmp = self.history_path + ".tmp.npz"
            self._write_history_temp(tmp, ts, data)
            os.replace(tmp, self.history_path)
        except Exception as exc:
            self.statusBar().showMessage(tr("保存历史失败。{}", "Could not save history. {}").format(exc), 5000)
            return False
        return True

    def _remove_history_file(self) -> None:
        with self._checkpoint_lock:
            self._checkpoint_generation += 1
            self._checkpoint_ts = None
            Path(self.history_path + ".recovery.npz").unlink(missing_ok=True)
        for path in (self.history_path, self.history_path + ".bak.npz"):
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except Exception:
                pass

    def _schedule_save(self) -> None:
        self._save_timer.start(400)

    def _settings_snapshot(self):
        data = {
            **self.cfg,
            "version": SCHEMA_VERSION,
            "tutorial_seen": self.tutorial_seen,
            "shortcuts": self.shortcut_keys,
            "source_expansion": self.source_tree.expansion(),
            "remember_sent": self.send_history.enabled,
            "clear_after_send": self.send_history.clear_after,
            "marker_modifier": self.marker_modifier,
            "theme": self.theme,
            "disabled_plugins": sorted(self.components.disabled),
            "active_decoder": next((k for k, item in self.extensions.installed.items()
                                    if item["kind"] == "decoder" and self.extension_active(k)), None),
            "keep_version": self.keep_version,
            "channel_width": self.channel_width,
            "update_source": self.update_source,
            "language": self.language,
            "ui_zoom": self.ui_zoom,
            "refresh_rate": self.refresh_rate,
            "commands": self.command_presets.presets,
            "channel_count": int(self.channel_count),
            "channel_names": [str(x)[:24] for x in self.channel_names],
            "channel_colors": self.channel_palette,
            "sync_x": self.sync_x,
            "visible": [bool(x) for x in self.channel_visible],
            "panels": [p.to_dict() for p in self.panels],
            "workspaces": [
                self._workspace_state(ws)
                for ws in self.workspaces
            ],
            "current_workspace": int(self.current_workspace),
            "window_s": float(self.window_spin.value()),
            "history_s": float(self.history_spin.value()),
            "protocol": self.protocol_combo.currentData(),
            "baud": self.baud_combo.currentText(),
            **self._serial_format(),
            "sample_rate": self.sample_rate_spin.value(),
            "clock_channel_ms": self.clock_channel.value(),
            "can_device_order": self.can_panel.device_order.isChecked(),
            "raw_mode": self.raw_mode.currentData(),
            "raw_ts": bool(self.raw_ts.isChecked()),
            "markers": self.markers,
            "show_markers": bool(self.show_markers),
            "show_marker_labels": bool(self.show_marker_labels),
            "source_colors": self.cfg.get("source_colors", {}),
            "snap_enabled": bool(self.snap_enabled),
            "snap_px": int(self.snap_px),
            "snap_near_point": bool(self.snap_near_point),
            "stack_sources": self.stack_sources,
            "dock_mode": self.dock_mode,
            "snap_mode": self.snap_mode,
            "line_width": self.line_width,
            "readout_opacity": self.readout_opacity,
            "separate_readings": self.separate_readings,
            "auto_unfollow_zoom": bool(self.auto_unfollow_zoom),
            "auto_unfollow_drag": bool(self.auto_unfollow_drag),
            "save_history": bool(self.save_history_enabled),
            "port": self.port_combo.currentData() or "",
            "show_all_ports": self.all_ports.isChecked(),
            "can_library": self.can_panel.library,
            "can_rates": self.can_panel.rate_override,
        }
        return data

    def _export_settings(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("导出完整配置", "Export complete settings"),
                                                       "infinilog-settings.json", "JSON (*.json)")
        if path:
            try:
                write_settings(path, self._settings_snapshot())
            except (OSError, ValueError) as exc:
                QtWidgets.QMessageBox.warning(self, APP_NAME, str(exc))

    def _import_settings(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("导入完整配置", "Import complete settings"),
                                                       "", "JSON (*.json)")
        if not path:
            return
        try:
            self._check_unlocked()
            data, _ = read_settings(path)
            if not any(key in data for key in ("baud", "workspaces", "panels", "channel_names", "theme")):
                raise ValueError(tr("未识别到完整配置", "This is not a complete settings profile"))
            if self.worker is not None or self.csv_job is not None:
                raise ValueError(tr("请先断开采集并结束 CSV 录制", "Disconnect and finish recording before importing"))
            if not self._config_error and not self._save_now():
                raise OSError(tr("当前配置备份失败", "Could not back up current settings"))
            if not self._save_history():
                raise OSError(tr("历史保存失败", "Could not save history"))
            source = Path(self.config_path)
            if source.is_file():
                stamp = time.time_ns()
                shutil.copy2(source, source.with_name(f"{source.stem}.pre-import-{stamp}{source.suffix}"))
            write_settings(source, data)
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, APP_NAME, str(exc))
            return
        self._pending_settings_restart = True
        QtWidgets.QApplication.instance().exit(23)

    def _update_project_name(self):
        from app.ui.projects import project_name
        name = project_name(self.config_path, CONFIG_PATH)
        self.project_caption.setToolTip(name)
        self.project_caption.setText(self.project_caption.fontMetrics().elidedText(name, QtCore.Qt.TextElideMode.ElideMiddle,158))
        if hasattr(self, "title_strip"):
            self._align_header()
        self.project_btn.setToolTip(tr("打开或新建工程", "Open or create project")+" · "+name)

    def _choose_project(self):
        from app.ui.projects import choose
        if (self.worker or self.can_panel.opened or self.can_panel.operation or self.csv_job or self.update_task
                or getattr(self,"scope_writer",None) and self.scope_writer.is_alive()):
            QtWidgets.QMessageBox.information(self, "INFINILOG", tr("请先停止采集并等待导出或更新完成", "Stop capture and wait for exports or updates first"))
            return
        if self._save_now():
            selected = choose(CONFIG_PATH, self.config_path, self, SKINS, ICON_PATH)
            self._update_project_name()
            override = getattr(QtWidgets.QApplication.instance(),"project_language",None)
            set_language(self.language)
            if selected and (selected != self.config_path or (override and override[1] != self.language)):
                self._next_project = selected
                QtWidgets.QApplication.exit(23)

    def _save_now(self) -> bool:
        if getattr(self, "_pending_settings_restart", False):
            return True
        if self._config_error:
            self.statusBar().showMessage(tr("配置文件无法读取，原文件已保留。", "Settings could not be read. Original file kept.")
                                         + " " + self._config_error, 7000)
            return False
        try:
            if self._config_source_version < SCHEMA_VERSION and Path(self.config_path).is_file():
                backup = Path(self.config_path + f".v{self._config_source_version}.bak")
                if not backup.exists():
                    shutil.copy2(self.config_path, backup)
            snapshot = self._settings_snapshot()
            tree.check_ids(snapshot["workspaces"])
            for ws in snapshot["workspaces"]:
                tree.check_workspace(ws)
            config = Path(self.config_path)
            if self._backup_recovered:
                shutil.copyfile(config, str(config)+f".damaged-{time.time_ns()}")
            elif config.exists():
                previous,_ = read_settings(config)
                if previous != snapshot or not Path(str(config)+".bak").exists():
                    write_settings(str(config)+".bak",previous)
            write_settings(self.config_path, snapshot)
            self._backup_recovered = False
            self._config_source_version = SCHEMA_VERSION
        except Exception as exc:
            self.statusBar().showMessage(tr("保存配置失败。{}", "Could not save settings. {}").format(exc), 3000)
            return False
        return True

    def _begin_close(self, updating=False) -> bool:
        if self._closing:
            return True
        self._closing = True
        if getattr(self,"scope_writer",None):
            self.scope_writer.join()
        self.can_panel.stop()
        if hasattr(self, "timer"):
            self.timer.stop()
        if self._save_timer.isActive():
            self._save_timer.stop()
        if self.read_api is not None:
            self.read_api.close()
            self.read_api = None
        # 先关闭串口句柄，再保存历史/配置，避免进程退出后端口仍被占用
        self._stop_source()
        if self.csv_job is not None:
            self.csv_job.join()
            self._poll_csv()
        if self._checkpoint_thread is not None:
            self._checkpoint_thread.join()
        history_saved = self._save_history()
        config_saved = self._save_now()
        try:
            self.qsettings.setValue("geometry", self.saveGeometry())
        except Exception:
            pass
        return history_saved and config_saved

    def _select_source(self, key):
        self.update_source = key
        self._schedule_save()

    def _skin_file(self, importing):
        dialog = QtWidgets.QFileDialog
        keys = ("accent", "surface", "edge", "plot")
        try:
            if importing:
                name, _ = dialog.getOpenFileName(self, tr("导入皮肤", "Import skin"), "", "JSON (*.json)")
                if not name:
                    return
                path = Path(name)
                if path.stat().st_size > 8192:
                    raise ValueError("Maximum 8 KiB")
                data = json.loads(path.read_text("utf-8-sig"))
                colors = tuple(data[k] for k in keys)
                if not all(isinstance(c, str) and re.fullmatch("#[0-9a-fA-F]{6}", c) for c in colors):
                    raise ValueError("Expected #RRGGBB")
                folder = SKIN_FOLDER
                folder.mkdir(exist_ok=True)
                dest = folder / (path.stem + ".json")
                if dest.resolve() != path.resolve():
                    with dest.open("x", encoding="utf8") as stream:
                        json.dump(dict(zip(keys, colors)), stream, indent=2)
                key = "user-" + path.stem
                SKINS[key] = colors
                self.select_skin(key)
                self.extension_panel.search.clear()
                self.extension_panel.status.setCurrentIndex(0)
                self.extension_panel.category.setCurrentIndex(self.extension_panel.category.findData("theme"))
                self.extension_panel.refresh()
                self.extension_panel.select("@" + key)
            else:
                key = self.theme
                name, _ = dialog.getSaveFileName(self, tr("导出皮肤", "Export skin"), key+".json", "JSON (*.json)")
                if name:
                    Path(name).write_text(json.dumps(dict(zip(keys, SKINS[key])), indent=2), "utf8")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            QtWidgets.QMessageBox.warning(self, tr("主题"), str(exc))

    def select_skin(self, key):
        if key not in SKINS:
            raise ValueError("Unknown skin")
        self.theme = key
        self._apply_style()
        self._schedule_save()

    def _choose_language(self, code):
        self.language = code
        self._schedule_save()
        self.statusBar().showMessage(tr("语言将在下次启动时切换", "Language changes on next launch"), 5000)

    def load_extension_themes(self):
        from app.plugins.extension_store import verify
        for key in self.extension_themes:
            SKINS.pop("ext-" + key, None)
        self.extension_themes.clear()
        for key, item in self.extensions.installed.items():
            if item["kind"] == "theme":
                data = verify(item, self.extensions.payload(item))
                SKINS["ext-" + key] = tuple(data[k] for k in ("accent", "surface", "edge", "plot"))
                self.extension_themes[key] = data

    def extension_active(self, key):
        if not key:
            return False
        if key in self.components.builtins or self.extensions.installed.get(key, {}).get("kind") == "component":
            return key not in self.components.disabled
        if key.startswith("@"):
            return self.theme == key[1:]
        if self.theme == "ext-" + key:
            return True
        item = self.extensions.installed.get(key)
        return bool(item and item["kind"] == "decoder" and
                    getattr(self.can_panel, "decoder_path", None) == self.extensions.payload(item))

    def show_component_plugin(self, kind):
        self.plugins_btn.click()
        panel = self.extension_panel
        panel.search.clear()
        panel.status.setCurrentIndex(0)
        panel.category.setCurrentIndex(panel.category.findData("component"))
        panel.select(self.components.owners.get(kind, kind.removeprefix("meter:")))

    def enable_extension(self, key, enabled, save=True):
        if key in self.components.builtins or self.extensions.installed.get(key, {}).get("kind") == "component":
            self.components.change(self, key, enabled)
            return
        if (enabled and self.extensions.installed[key]["kind"] == "theme") or (
                not enabled and self.theme == "ext-" + key):
            self.theme = "ext-" + key if enabled else "studio"
            self._apply_style()
        else:
            self.can_panel._set_decoder(self.extensions.payload(self.extensions.installed[key]) if enabled else None)
        if save:
            self._schedule_save()

    def _run_update_task(self, operation, callback, status, quiet=False, detail=None, plugin=False):
        if self.update_task:
            return
        original_caption = self.update_btn.text()
        self.update_btn.setText(tr("检查中…","Checking…") if quiet else tr("更新中…","Updating…"))
        self.update_dialog = None
        if not quiet:
            dialog = self.update_dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(tr("插件", "Plugins") if plugin else tr("版本更新", "Software update"))
            dialog.setMinimumWidth(460)
            column = QtWidgets.QVBoxLayout(dialog)
            self.update_heading = QtWidgets.QLabel(status)
            self.update_detail = QtWidgets.QLabel(detail or {"auto":tr("自动选择下载源","Automatic source"),"github":"GitHub","gitee":"Gitee"}[self.update_source])
            self.update_bar = QtWidgets.QProgressBar()
            self.update_bar.setRange(0,0)
            self.update_bar.setMinimumHeight(18)
            column.addWidget(self.update_heading)
            column.addWidget(self.update_bar)
            column.addWidget(self.update_detail)
            background = QtWidgets.QPushButton(tr("后台运行","Run in background"))
            background.setMinimumWidth(background.fontMetrics().horizontalAdvance(background.text()) + 44)
            background.clicked.connect(dialog.hide)
            column.addWidget(background,0,QtCore.Qt.AlignmentFlag.AlignRight)
            dialog.show()
        self.update_btn.setEnabled(False)
        self.statusBar().showMessage(status)
        task = UpdateTask(operation, self)
        self.update_task = task

        def completed(result, error):
            task.wait()
            self.update_task = None
            task.deleteLater()
            if self.update_dialog:
                self.update_dialog.hide()
                self.update_dialog.deleteLater()
                self.update_dialog = None
            self.update_btn.setText(original_caption)
            self.update_btn.setEnabled(True)
            self.statusBar().clearMessage()
            if error is not None:
                if not quiet:
                    message_panel(self, tr("插件", "Plugins") if plugin else tr("版本更新", "Software update"), tr("更新失败", "Update failed"), str(error)).open()
            else:
                callback(result)

        task.phase.connect(self._update_phase)
        task.progress.connect(self._show_update_progress)
        task.completed.connect(completed)
        task.start()

    @QtCore.Slot(str,int)
    def _update_phase(self, phase, size):
        if not self.update_dialog:
            return
        self.update_bar.setRange(0,size)
        self.update_bar.setValue(0)
        if phase == "extract":
            self.update_heading.setText(tr("校验通过，正在解压并检查版本…","Verified. Extracting and checking version…"))
            self.update_btn.setText(tr("解压中…","Extracting…"))
        else:
            self.update_heading.setText(tr("正在读取并校验更新包…","Reading and verifying package…"))
            self.update_btn.setText(tr("读取中…","Reading…"))
            self._download_started = time.monotonic()

    @QtCore.Slot(int)
    def _show_update_progress(self, size):
        if not size:
            self._download_index += 1
            self._download_started = time.monotonic()
        provider = self._download_names[min(self._download_index,len(self._download_names)-1)]
        speed = size / 1048576 / max(.01,time.monotonic()-self._download_started)
        if not self.update_dialog:
            return
        if not size:
            self.update_heading.setText(tr("正在切换下载源…","Switching source…"))
            self.update_bar.setRange(0,0)
            self.update_btn.setText(tr("切源中…","Retrying…"))
        total = self.update_bar.maximum()
        if total:
            self.update_bar.setValue(size)
        amount = f"{size/1048576:.1f}" + (f" / {total/1048576:.1f}" if total else "")
        label = f"{provider} · {amount} MiB · {speed:.1f} MiB/s"
        self.update_detail.setText(label)
        self.statusBar().showMessage(label)
        if total:
            self.update_btn.setText(f"{min(100,100*size//total)}%")

    def _startup_check(self):
        if self.update_task or self.cached_archive or self.pending_update or not self.auto_check.isChecked():
            return
        def announce(release):
            if release:
                self.update_btn.setText(f"↑ {release.version}")
                self.statusBar().showMessage(tr("有可用更新，点击版本菜单查看", "Update available in the version menu"), 8000)
        self._run_update_task(lambda: find_update(self.update_source), announce, "", quiet=True)

    def _version_clicked(self):
        if self.cached_archive or self.pending_update:
            self._resume_update()
        else:
            self._check_update()

    def _show_release_notes(self):
        path = Path(getattr(sys, "_MEIPASS", _HERE)) / "docs" / "release-notes.json"
        try:
            notes = json.loads(path.read_text(encoding="utf8"))[VERSION][tr("zh", "en")]
            body = "\n\n".join(f"• {text}" for text in notes)
        except (OSError, ValueError, KeyError, TypeError):
            body = tr("本版本尚未附带更新摘要。", "This release has no bundled notes.")
        dialog = message_panel(self, tr("本次更新", "What's new"), f"INFINILOG {VERSION}", body)
        dialog.show()

    def _check_update(self):
        self._run_update_task(lambda: find_update(self.update_source), self._offer_download, tr("正在检查更新…", "Checking for updates…"))

    def _offer_download(self, release):
        title = tr("检查更新", "Check for updates")
        if release is None:
            source = {"auto": "GitHub + Gitee", "github": "GitHub", "gitee": "Gitee"}[self.update_source]
            message_panel(self, title, tr(
                "当前版本 v{} · {}\n未发现更高版本。", "Current v{} · {}\nNo newer version found.").format(VERSION, source)).open()
            return
        if not _FROZEN or sys.platform != "win32":
            message_panel(self, title, tr("可用版本 {} · 请在 Windows 便携版中安装", "Available {} · Install from the Windows portable app").format(release.version)).open()
            return
        dialog = message_panel(self, title, f"INFINILOG {release.version} · {release.source}",
                               tr("下载并校验更新包？", "Download and verify the update?"),
                               tr("下载", "Download"), release.notes)
        if dialog.exec():
            self._prepare_update(release=release)

    def _local_update(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("选择更新包", "Select update archive"), "", "INFINILOG (*.zip)"
        )
        if path:
            self._prepare_update(archive=path)

    def _prepare_update(self, **source):
        release = source.get("release")
        self._download_started = time.monotonic()
        self._download_index = 0
        self._download_names = ([release.source, "GitHub" if release.source=="Gitee" else "Gitee"]
                                if release else ["ZIP"])
        self._run_update_task(
            lambda: stage_update(Path(_HERE), progress=self.update_task.progress.emit, phase=self.update_task.phase.emit, **source), self._install_update,
            tr("正在准备更新包", "Preparing update") + " · " + (release.version if release else "ZIP"),
            detail=self._download_names[0],
        )

    def _resume_update(self):
        if self.cached_archive:
            self._prepare_update(archive=self.cached_archive)
        elif self.pending_update:
            self._install_update(self.pending_update)

    def _install_update(self, update, rollback=False):
        if rollback:
            stage, version = update
            title = tr("回退版本", "Rollback")
            answer = message_panel(self, title, tr(
                "回退到 {} 并重启？保留当前配置和历史，旧版可能无法识别新增设置。",
                "Restore {} and restart? Current data is retained but older versions may ignore newer settings.").format(version), confirm=title).exec()
            if not answer:
                shutil.rmtree(stage, ignore_errors=True)
                return
        else:
            if self.cached_archive:
                marker = Path(_HERE) / ".infinilog-pending"
                if cached_package(_HERE) == self.cached_archive:
                    try:
                        marker.unlink(missing_ok=True)
                    except OSError:
                        pass
                    else:
                        shutil.rmtree(self.cached_archive.parent, ignore_errors=True)
                self.cached_archive = None
            if self.pending_update and self.pending_update != update:
                shutil.rmtree(self.pending_update[0], ignore_errors=True)
            self.pending_update = None
            self.install_action.setVisible(False)
            self.update_btn.setText(f"v{VERSION}")
            stage, version = update
            title = tr("安装更新", "Install update")
            answer = message_panel(
                self, title,
                tr("安装 {} 并重启？当前配置和波形历史会先保存。",
                   "Install {} and restart? Settings and waveform history will be saved first.").format(version),
                confirm=title,
            ).exec()
            if not answer:
                try:
                    defer_update(stage)
                    self.cached_archive = stage / "package.zip"
                    shutil.rmtree(stage / "payload", ignore_errors=True)
                except OSError:
                    self.pending_update = update
                self.install_action.setVisible(True)
                self.update_btn.setText(f"↑ {version}")
                self.statusBar().showMessage(tr("可从版本菜单继续安装", "Resume installation from the version menu"), 8000)
                return
        try:
            if not self._begin_close(updating=True):
                raise OSError(tr("保存配置或历史失败，已停止安装。", "Settings or history could not be saved. Update cancelled."))
            (stage / "package.zip").unlink(missing_ok=True)
            (stage / "package.zip.sha256").unlink(missing_ok=True)
            if self.keep_version and not rollback:
                (stage / "retain").write_text(VERSION, encoding="ascii")
            launch_installer(Path(_HERE), stage, self.config_path)
        except OSError as exc:
            self._closing = False
            self.timer.start()
            shutil.rmtree(stage, ignore_errors=True)
            message_panel(self, title, str(exc)).open()
            return
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.update_task is not None:
            self.statusBar().showMessage(tr("更新检查或校验正在进行。", "Update check or verification is in progress."))
            event.ignore()
            return
        if self.pending_update:
            shutil.rmtree(self.pending_update[0], ignore_errors=True)
            self.pending_update = None
        self._begin_close()
        event.accept()
        super().closeEvent(event)


# ----------------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------------
def write_crash(context, info):
    try:
        with open(CRASH_LOG, "a", encoding="utf-8") as stream:
            stream.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] INFINILOG {VERSION} · {context}\n")
            traceback.print_exception(*info, file=stream)
    except OSError:
        pass


def main() -> int:
    if sys.argv[1:2] == ["--can-native-helper"]:
        from app.can.dm_can_native import run_helper
        return run_helper(sys.argv[2:])
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — 串口示波器")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--demo", action="store_true", help="启动 18 路 1 kHz 演示数据")
    parser.add_argument("--screenshot", default="", help="N 秒后保存界面截图并退出")
    parser.add_argument("--port", default="", help="自动选择串口，如 COM32")
    parser.add_argument("--baud", type=int, default=0, help="波特率，如 115200")
    parser.add_argument("--protocol", choices=PROTOCOLS, default="", help=tr("协议"))
    parser.add_argument("--config", default="", help="配置文件路径（默认 infinilog_config.json）")
    args = parser.parse_args()

    pg.setConfigOptions(antialias=False, foreground="#cfd8dc", background="#0b1016")
    app = QtWidgets.QApplication(sys.argv)
    from app.ui.dialogs import install
    install(app, ICON_PATH)
    app.setStyle("Fusion")
    app.setFont(chart_font(QtGui.QFont("Microsoft YaHei UI", 10)))

    def excepthook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        write_crash("Unhandled exception", (exc_type, exc, tb))
        try:
            QtWidgets.QMessageBox.critical(None, tr("程序错误"), "发生未处理错误，详情见 infinilog_crash.log\n\n" + text[-1200:])
        except Exception:
            sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = excepthook
    threading.excepthook = lambda args: write_crash(
        f"Thread {args.thread.name if args.thread else '?'}", (args.exc_type, args.exc_value, args.exc_traceback)
    )
    try:
        fault_stream = open(CRASH_LOG, "a", encoding="utf-8")
        fault_stream.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] INFINILOG {VERSION} session pid={os.getpid()} Qt={QtCore.qVersion()}\n")
        fault_stream.flush()
        faulthandler.enable(fault_stream, all_threads=True)
    except OSError:
        fault_stream = None

    if not (args.config or args.port or args.demo or args.screenshot):
        from app.ui.projects import choose
        args.config = choose(CONFIG_PATH, skins=SKINS, icon=ICON_PATH)
        if not args.config:
            return 0
    win = MainWindow(config_path=args.config)
    if not args.screenshot:
        index = Path(win.config_path).parent / ".recordings"
        if index.exists():
            def recover():
                for path in recover_recordings(index):
                    win.recovered.emit(str(path))
            win.recovered.connect(lambda path: win.statusBar().showMessage(
                tr("已恢复录制文件 ", "Recovered recording ") + path, 30000))
            threading.Thread(target=recover, daemon=True).start()
    if args.demo:
        # 命令行演示不覆盖用户的持久化历史（不修改用户的设置）
        win._skip_history_on_close = True
    app.aboutToQuit.connect(win._begin_close)
    win.show()
    if hasattr(win, "auto_check") and not (args.screenshot or args.demo):
        QtCore.QTimer.singleShot(3000, win, win._startup_check)
        if not win._config_error:
            QtCore.QTimer.singleShot(10000, win, lambda: threading.Thread(
                target=cleanup_installed, args=(_HERE,), name="update-cleanup", daemon=True).start())
    win._install_shortcuts()
    if _FROZEN and not (args.demo or args.screenshot or args.port):
        previous = win.qsettings.value("lastSeenVersion", "")
        win.qsettings.setValue("lastSeenVersion", VERSION)
        upgraded = (Path(_HERE) / "infinilog_update.log").is_file() or any(Path(_HERE).glob(".infinilog-update-*/previous/INFINILOG.exe"))
        if previous != VERSION and (previous or upgraded) and win.tutorial_seen:
            win._show_release_notes()
    if not (args.demo or args.screenshot or args.port or win.tutorial_seen):
        QtCore.QTimer.singleShot(0, win._show_tutorial)
    if args.port:
        win._select_port(args.port)
    if args.baud:
        win.baud_combo.setCurrentText(str(args.baud))
    if args.protocol:
        idx = win.protocol_combo.findData(args.protocol)
        if idx < 0:
            idx = win.protocol_combo.findText(args.protocol)
        if idx >= 0:
            win.protocol_combo.setCurrentIndex(idx)
    if args.demo:
        QtCore.QTimer.singleShot(250, win._start_demo)
    if args.screenshot:
        target = os.path.abspath(args.screenshot)

        def grab() -> None:
            win.grab().save(target)
            win.close()
            app.quit()

        QtCore.QTimer.singleShot(3500, grab)

    try:
        result = app.exec()
        while result == 23 and (getattr(win, "_pending_settings_restart", False) or hasattr(win, "_next_project")):
            config_path = getattr(win, "_next_project", win.config_path)
            win._begin_close()
            app.aboutToQuit.disconnect(win._begin_close)
            win.close()
            win = MainWindow(config_path=config_path)
            app.aboutToQuit.connect(win._begin_close)
            win.show()
            win._install_shortcuts()
            result = app.exec()
        if fault_stream is not None:
            try:
                fault_stream.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] pid={os.getpid()} Qt exit={result}\n")
            except OSError:
                pass
        return result
    finally:
        if fault_stream is not None:
            faulthandler.disable()
            fault_stream.close()


if __name__ == "__main__":
    raise SystemExit(main())
