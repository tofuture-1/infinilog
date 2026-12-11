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
    from workspace_widgets import (
        ActivityButton, ChannelNameEdit, ConnectionLamp, FocusWheelGuard, FrostedCard,
        TimeRangeSlider, WorkbenchSurface,
    )
    from localization import tr, set_language, is_english
    from serial_commands import CommandPresets, LINE_ENDINGS, encode_payload, validate_presets
    from serial_read_api import CommandGrant, SampleReadServer
    from can_panel import CanPanel
    from config_migration import SCHEMA_VERSION, read_settings, write_settings
    from app_update import VERSION, latest_release, stage_update, launch_installer
except ImportError as exc:  # pragma: no cover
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
JF_TAIL = b"\x00\x00\x80\x7f"
MAX_CHANNELS = 32
CAPACITY = 600000
RAW_DISPLAY_BYTES = 4096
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
class ParserBase:
    name = "Base"

    def __init__(self, max_channels: int = MAX_CHANNELS):
        self.max_channels = max_channels
        self.buf = bytearray()
        self.frames = 0
        self.resyncs = 0
        self.channels = 0

    def feed(self, data: bytes) -> list[np.ndarray]:
        raise NotImplementedError


class JustFloatParser(ParserBase):
    name = "JustFloat"

    def __init__(self, max_channels: int = MAX_CHANNELS):
        super().__init__(max_channels=max_channels)
        self._candidate_n = 0
        self._stable = 0
        self._candidate = None

    def feed(self, data: bytes) -> list[np.ndarray]:
        self.buf.extend(data)
        if len(self.buf) > 2_000_000:
            del self.buf[:-1_000_000]

        out: list[np.ndarray] = []
        pos = 0
        while True:
            idx = self.buf.find(JF_TAIL, pos)
            if idx < 0:
                break
            frame = self.buf[pos:idx]
            pos = idx + len(JF_TAIL)
            if len(frame) < 4 or len(frame) % 4 != 0:
                self.resyncs += 1
                continue
            n = len(frame) // 4
            if n < 1 or n > self.max_channels:
                self.resyncs += 1
                continue
            arr = np.frombuffer(bytes(frame), dtype="<f4").astype(np.float32, copy=True)
            if not np.all(np.isfinite(arr)) or float(np.max(np.abs(arr))) > 1e12:
                self.resyncs += 1
                continue
            # 连接/重连时第一包可能是从半帧开始的残帧；
            # 连续两帧通道数一致才认可，避免一次截断把通道数永久加多。
            if n != self._candidate_n:
                self._candidate_n = n
                self._stable = 1
                self._candidate = arr
                continue
            self._stable += 1
            if self._candidate is not None:
                out.append(self._candidate)
                self.frames += 1
                self._candidate = None
            self.channels = n
            self.frames += 1
            out.append(arr)

        if pos:
            del self.buf[:pos]
        return out


class FireWaterParser(ParserBase):
    name = "FireWater"

    def feed(self, data: bytes) -> list[np.ndarray]:
        self.buf.extend(data)
        if len(self.buf) > 2_000_000:
            del self.buf[:-1_000_000]

        out: list[np.ndarray] = []
        while True:
            idx = self.buf.find(b"\n")
            if idx < 0:
                break
            line = bytes(self.buf[:idx]).strip()
            del self.buf[: idx + 1]
            if not line:
                continue
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            values: list[float] = []
            for token in re.split(r"[,;\s]+", text):
                if not token:
                    continue
                if ":" in token:
                    token = token.rsplit(":", 1)[-1]
                try:
                    values.append(float(token))
                except ValueError:
                    continue
            if not values:
                continue
            if len(values) > self.max_channels:
                values = values[: self.max_channels]
            self.channels = max(self.channels, len(values))
            self.frames += 1
            out.append(np.asarray(values, dtype=np.float32))
        return out


class RawParser(ParserBase):
    name = "RawData"

    def feed(self, data: bytes) -> list[np.ndarray]:
        return []


def make_parser(name: str) -> ParserBase:
    return {
        "JustFloat": JustFloatParser,
        "FireWater": FireWaterParser,
        "RawData": RawParser,
    }.get(name, JustFloatParser)()


# ----------------------------------------------------------------------------
# 环形缓冲
# ----------------------------------------------------------------------------
class ChannelBuffer:
    """固定容量的环形缓冲，按时间查询时最多查找两段连续数据。"""

    def __init__(self, channels: int = 1, capacity: int = CAPACITY):
        self.capacity = capacity
        self.channels = 0
        self.data: Optional[np.ndarray] = None
        self.ts: Optional[np.ndarray] = None
        self.count = 0
        self.lock = threading.Lock()
        self.reset(channels)

    def reset(self, channels: Optional[int] = None) -> None:
        with self.lock:
            if channels is not None:
                self.channels = max(1, min(int(channels), MAX_CHANNELS))
            self.channels = max(1, self.channels)
            self.data = np.full((self.channels, self.capacity), np.nan, dtype=np.float32)
            self.ts = np.zeros(self.capacity, dtype=np.float64)
            self.count = 0
            self.next_index = 0

    def append(self, frame: np.ndarray, t: float) -> None:
        n = int(frame.size)
        if n <= 0:
            return
        with self.lock:
            n = min(n, MAX_CHANNELS)
            if n > self.channels:
                new = np.full((n, self.capacity), np.nan, dtype=np.float32)
                new[:self.channels] = self.data
                self.data = new
                self.channels = n
            i = self.next_index
            self.data[:n, i] = frame[:n]
            if n < self.channels:
                self.data[n:, i] = np.nan
            self.ts[i] = t
            self.next_index = (i + 1) % self.capacity
            self.count = min(self.count + 1, self.capacity)

    def append_batch(self, frames, times):
        channels = frames.shape[1]
        count = len(times)
        if not count or not channels:
            return
        frames, times = frames[-self.capacity:, :MAX_CHANNELS], times[-self.capacity:]
        channels = frames.shape[1]
        with self.lock:
            if channels > self.channels:
                expanded = np.full((channels, self.capacity), np.nan, dtype=np.float32)
                expanded[:self.channels] = self.data
                self.data, self.channels = expanded, channels
            first = min(len(times), self.capacity - self.next_index)
            for start, stop, offset in ((self.next_index, self.next_index + first, 0),
                                        (0, len(times) - first, first)):
                end = offset + stop - start
                self.data[:channels, start:stop] = frames[offset:end].T
                self.data[channels:, start:stop] = np.nan
                self.ts[start:stop] = times[offset:end]
            self.next_index = (self.next_index + len(times)) % self.capacity
            self.count = min(self.count + count, self.capacity)

    def latest_ts(self) -> Optional[float]:
        with self.lock:
            if self.count < 1 or self.ts is None:
                return None
            return float(self.ts[self.next_index - 1])

    def oldest_ts(self) -> Optional[float]:
        with self.lock:
            if self.count == 0:
                return None
            return float(self.ts[(self.next_index - self.count) % self.capacity])

    def export(self):
        return self.snapshot_range(-math.inf, math.inf)

    def load(self, ts: np.ndarray, data: np.ndarray) -> None:
        if ts is None or data is None:
            return
        n = min(len(ts), data.shape[1], self.capacity)
        if n < 1:
            return
        ts = np.asarray(ts, dtype=np.float64)[-n:]
        data = np.asarray(data, dtype=np.float32)[:, -n:]
        with self.lock:
            if data.shape[0] > self.channels:
                self.channels = min(MAX_CHANNELS, data.shape[0])
                self.data = np.full((self.channels, self.capacity), np.nan, dtype=np.float32)
            if self.data is None:
                self.data = np.full((self.channels, self.capacity), np.nan, dtype=np.float32)
            if self.ts is None:
                self.ts = np.zeros(self.capacity, dtype=np.float64)
            self.data[:, :n] = np.nan
            m = min(self.channels, data.shape[0])
            self.data[:m, :n] = data[:m, :]
            self.ts[:n] = ts
            self.count = n
            self.next_index = n % self.capacity

    def latest(self):
        with self.lock:
            if self.count < 1 or self.data is None or self.ts is None:
                return None, None
            i = self.next_index - 1
            return float(self.ts[i]), self.data[:, i].copy()

    def nearest_sample(self, x, start, end):
        with self.lock:
            if not self.count:
                return None
            first = (self.next_index - self.count) % self.capacity
            stop = first + self.count
            best = None
            for lo, hi in ((first, min(stop, self.capacity)), (0, max(0, stop - self.capacity))):
                times = self.ts[lo:hi]
                left = int(times.searchsorted(start))
                right = int(times.searchsorted(end, side="right"))
                if left == right:
                    continue
                at = int(times.searchsorted(x))
                for index in {max(left, min(right - 1, at - 1)), max(left, min(right - 1, at))}:
                    timestamp = float(times[index])
                    candidate = (abs(timestamp - x), timestamp, lo + index)
                    if best is None or candidate < best:
                        best = candidate
            return None if best is None else (best[1], self.data[:, best[2]].copy())

    def snapshot_range(self, t0: float, t1: float, max_rows: Optional[int] = None, channels=None):
        with self.lock:
            if self.count == 0:
                return None, None
            start = (self.next_index - self.count) % self.capacity
            end = start + self.count
            spans = [(start, min(end, self.capacity))]
            if end > self.capacity:
                spans.append((0, end - self.capacity))
            times, values = [], []
            remaining = max_rows
            for lo, hi in reversed(spans):
                ts = self.ts[lo:hi]
                k0 = lo + int(np.searchsorted(ts, float(t0), side="left"))
                k1 = lo + int(np.searchsorted(ts, float(t1), side="right"))
                if k0 < k1:
                    if remaining is not None:
                        k0 = max(k0, k1 - remaining)
                        remaining -= k1 - k0
                    times.append(self.ts[k0:k1])
                    block = self.data[:, k0:k1]
                    values.append(block if channels is None else block[list(channels)])
                    if remaining == 0:
                        break
            if not times:
                return None, None
            if len(times) == 1:
                return times[0].copy(), values[0].copy() if channels is None else values[0]
            return np.concatenate(times[::-1]), np.concatenate(values[::-1], axis=1)


def peak_samples(ts: np.ndarray, data: np.ndarray, max_points: int):
    """按通道保留分桶极值的原始时间，以及端点和缺失值断点。"""
    if ts.size <= max_points:
        return ts, data
    has_gaps = not np.isfinite(data).all()
    points_per_bucket = 3 if has_gaps else 2
    step = math.ceil((ts.size - 2) / ((max_points - 2) // points_per_bucket))
    offsets = np.arange(1, ts.size - 1, step)
    padded = np.empty((data.shape[0], offsets.size * step), dtype=data.dtype)
    padded[:, :ts.size - 2] = data[:, 1:-1]
    padded[:, ts.size - 2:] = np.nan if has_gaps else data[:, -2:-1]
    buckets = padded.reshape(data.shape[0], -1, step)
    if has_gaps:
        finite = np.isfinite(buckets)
        low = np.where(finite, buckets, np.inf).argmin(axis=2)
        high = np.where(finite, buckets, -np.inf).argmax(axis=2)
        missing = ~finite & (offsets[:, None] + np.arange(step) < ts.size - 1)
        gap = np.where(missing.any(axis=2), missing.argmax(axis=2), low)
        extrema = (low, high, gap)
    else:
        extrema = (buckets.argmin(axis=2), buckets.argmax(axis=2))
    indices = np.sort(np.stack(extrema, axis=2), axis=2) + offsets[:, None]
    indices = np.concatenate((
        np.zeros((data.shape[0], 1), dtype=int),
        indices.reshape(data.shape[0], -1),
        np.full((data.shape[0], 1), ts.size - 1, dtype=int),
    ), axis=1)
    return ts[indices], np.take_along_axis(data, indices, axis=1)


class CsvExport(threading.Thread):
    """连续录制和历史选区共用后台写盘与文件收尾逻辑。"""

    def __init__(self, path, names, snapshot=None):
        super().__init__()
        self.path = path
        self.names = names
        self.snapshot = snapshot
        self.pending = queue.Queue(maxsize=8192)
        self._pending_rows = 0
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.error = ""
        self.partial_path = ""
        self.rows = 0

    def append(self, t, frame):
        self.append_batch(((t, frame),))

    def append_batch(self, records):
        with self.lock:
            if self.stopping.is_set():
                return
            count = len(records)
            try:
                if self._pending_rows + count > 65536:
                    raise queue.Full
                self.pending.put_nowait(records)
                self._pending_rows += count
            except queue.Full:
                self.error = tr("写盘积压超过缓冲上限，录制提前结束", "Recording stopped because the disk backlog exceeded its buffer")
                self.stopping.set()

    def finish(self):
        with self.lock:
            self.stopping.set()

    def run(self):
        try:
            folder = os.path.dirname(os.path.abspath(self.path))
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8-sig", newline="", dir=folder,
                prefix="infinilog-", suffix=".csv.part", delete=False,
            ) as file:
                self.partial_path = file.name
                writer = csv.writer(file)
                writer.writerow(["time_s", *self.names])
                synced_at = time.monotonic()

                def sync_partial(force=False):
                    nonlocal synced_at
                    now = time.monotonic()
                    if force or now - synced_at >= 2:
                        file.flush()
                        os.fsync(file.fileno())
                        synced_at = now
                if self.snapshot is not None:
                    ts, data = self.snapshot
                    for t, frame in zip(ts, data.T):
                        self._write_row(writer, t, frame)
                        sync_partial()
                else:
                    while not self.stopping.is_set() or not self.pending.empty():
                        try:
                            records = self.pending.get(timeout=0.1)
                        except queue.Empty:
                            sync_partial()
                            continue
                        with self.lock:
                            self._pending_rows -= len(records)
                        for t, frame in records:
                            self._write_row(writer, t, frame)
                        sync_partial()
                sync_partial(force=True)
            if not self.error:
                os.replace(self.partial_path, self.path)
                self.partial_path = ""
        except Exception as exc:
            self.error = str(exc)
            self.finish()

    def _write_row(self, writer, t, frame):
        values = [str(value) if math.isfinite(value) else "" for value in frame]
        writer.writerow([t, *values, *([""] * (len(self.names) - len(values)))])
        self.rows += 1


# ----------------------------------------------------------------------------
# 数据源线程
# ----------------------------------------------------------------------------
class BaseSource(QtCore.QThread):
    error = QtCore.Signal(str)
    send_error = QtCore.Signal(str)
    closed = QtCore.Signal()
    channels_changed = QtCore.Signal(int)

    def __init__(self, buffer: ChannelBuffer):
        super().__init__()
        self.buffer = buffer
        self.running = True
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.frames = 0
        self.paused = False
        self.dropped_frames = 0
        self.dropped_bytes = 0
        self.raw_lock = threading.Lock()
        self.raw_chunks: deque[tuple[float, bytes]] = deque(maxlen=512)
        self.recorder: Optional[CsvExport] = None

    def _store_frame(self, frame: np.ndarray, t: float) -> None:
        self.buffer.append(frame, t)
        recorder = self.recorder
        if recorder is not None:
            recorder.append(t, frame)
        self.frames += 1

    def set_paused(self, paused: bool) -> None:
        """停止接收：串口保持打开，期间新数据丢弃。"""
        self.paused = bool(paused)

    def drain_raw(self) -> list[tuple[float, bytes]]:
        with self.raw_lock:
            if not self.raw_chunks:
                return []
            chunks = list(self.raw_chunks)
            self.raw_chunks.clear()
            return chunks

    def send(self, data: bytes) -> bool:
        return False

    def stop(self) -> None:
        self.running = False


class SerialWorker(BaseSource):
    def __init__(
        self,
        buffer: ChannelBuffer,
        port: str,
        baud: int,
        protocol: str,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: float = 1,
        xonxoff: bool = False,
        rtscts: bool = False,
        dsrdtr: bool = False,
        time_offset: float = 0.0,
        sample_rate: int = 0,
    ):
        super().__init__(buffer)
        self.port = port
        self.baud = baud
        self.parser = make_parser(protocol)
        self.bytesize = bytesize
        self.parity = parity
        self.stopbits = stopbits
        self.xonxoff = xonxoff
        self.rtscts = rtscts
        self.dsrdtr = dsrdtr
        self.time_offset = float(time_offset)
        self.ser: Optional[serial.Serial] = None
        self.tx_pending = queue.Queue(maxsize=32)
        self.tx_lock = threading.Lock()
        self.tx_log = deque(maxlen=256)
        self.sample_rate = sample_rate
        self._last_frame_t = None
        self._clock_synced = False
        self.frame_channels = 0
        self._t0 = 0.0

    def stop(self) -> None:
        with self.tx_lock:
            self.running = False
        try:
            if self.ser is not None and self.ser.is_open:
                self.ser.close()
        except Exception:
            pass

    def run(self) -> None:
        try:
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baud,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                timeout=0.02,
                write_timeout=0.2,
                xonxoff=self.xonxoff,
                rtscts=self.rtscts,
                dsrdtr=self.dsrdtr,
            )
        except Exception as exc:
            self.error.emit(tr("打开 {} 失败。{}", "Could not open {}. {}").format(self.port, exc))
            self.closed.emit()
            return

        self._t0 = time.perf_counter()
        try:
            while self.running:
                self._write_pending()
                try:
                    waiting = int(self.ser.in_waiting)
                    data = self.ser.read(min(waiting, 65536) if waiting > 0 else 1)
                except Exception as exc:
                    if self.running:
                        self.error.emit(tr("串口读取失败。{}", "Serial read failed. {}").format(exc))
                    break
                if not data:
                    continue
                arrival = self.time_offset + time.perf_counter() - self._t0
                self.rx_bytes += len(data)
                if not self.paused:
                    with self.raw_lock:
                        self.raw_chunks.append((time.time(), data))
                frames = self.parser.feed(data)
                if self.paused:
                    self.dropped_frames += len(frames)
                    self.dropped_bytes += len(data)
                    self._clock_synced = False
                    continue
                self._append_batch(frames, arrival)
        finally:
            with self.tx_lock:
                self.running = False
            while True:
                try:
                    _, completed, _, _ = self.tx_pending.get_nowait()
                except queue.Empty:
                    break
                if completed is not None:
                    completed("cancelled", 0)
            try:
                if self.ser and self.ser.is_open:
                    self.ser.close()
            except Exception:
                pass
            self.closed.emit()

    def _append_batch(self, frames: list[np.ndarray], arrival: float) -> None:
        if not frames:
            return
        start = max(self.time_offset, self._last_frame_t or self.time_offset)
        if self.sample_rate:
            step = 1.0 / self.sample_rate
            first = start + step
            if not self._clock_synced:
                first = max(first, arrival - (len(frames) - 1) * step)
        else:
            step = max(0.0, arrival - start) / len(frames)
            if not self._clock_synced:
                step = min(step, 0.02 / len(frames))
            first = arrival - (len(frames) - 1) * step
        self._clock_synced = True
        first = max(first, start)
        times = first + np.arange(len(frames), dtype=np.float64) * step
        old_channels = self.buffer.channels
        self.frame_channels = int(frames[-1].size)
        if len(frames) > 1 and all(frame.size == self.frame_channels for frame in frames):
            self.buffer.append_batch(np.stack(frames), times)
            recorder = self.recorder
            if recorder is not None:
                recorder.append_batch(tuple(zip(times, frames)))
            self.frames += len(frames)
        else:
            for t, frame in zip(times, frames):
                self._store_frame(frame, t)
        self._last_frame_t = float(times[-1])
        if self.buffer.channels > old_channels:
            self.channels_changed.emit(self.buffer.channels)

    def send(self, data: bytes, *, completed=None, permitted=None, origin="TX") -> bool:
        with self.tx_lock:
            if not self.running or not self.ser or not self.ser.is_open or (permitted and not permitted()):
                return False
            try:
                self.tx_pending.put_nowait((data, completed, permitted, origin))
                return True
            except queue.Full:
                return False

    def _write_pending(self) -> None:
        try:
            data, completed, permitted, origin = self.tx_pending.get_nowait()
        except queue.Empty:
            return
        if not self.running or (permitted and not permitted()):
            if completed is not None:
                completed("cancelled", 0)
            return
        try:
            written = self.ser.write(data)
            self.tx_bytes += written
            if written:
                with self.raw_lock:
                    self.tx_log.append((time.time(), origin, data[:min(written, RAW_DISPLAY_BYTES)]))
            if written != len(data):
                self.send_error.emit(tr("仅发送了 {}/{} 字节。", "Only sent {}/{} bytes.").format(written, len(data)))
        except Exception as exc:
            if completed is not None:
                completed("failed", None)
            if self.running:
                self.send_error.emit(tr("发送失败，可能已发送部分数据。{}", "Send failed. Some bytes may have reached the device. {}").format(exc))
        else:
            if completed is not None:
                completed("sent" if written == len(data) else "partial", written)


class DemoWorker(BaseSource):
    def __init__(self, buffer: ChannelBuffer, channels: int = 18, rate: int = 1000, time_offset: float = 0):
        super().__init__(buffer)
        self.channels = channels
        self.rate = rate
        self.time_offset = time_offset

    def run(self) -> None:
        t0 = time.perf_counter()
        next_t = t0
        while self.running:
            now = time.perf_counter()
            if now < next_t:
                time.sleep(min(0.003, next_t - now))
                continue
            t = now - t0
            vals = np.empty(self.channels, dtype=np.float32)
            for k in range(self.channels):
                freq = 0.25 + 0.13 * k
                amp = 1.0 + 0.28 * k
                vals[k] = (
                    amp * math.sin(2.0 * math.pi * freq * t + 0.55 * k)
                    + 0.06 * math.sin(2.0 * math.pi * 19.0 * t + k)
                )
            if self.channels > 3:
                vals[2] = 3.0 if int(t * 0.5) % 2 else -3.0
            if self.paused:
                self.dropped_frames += 1
                self.dropped_bytes += vals.nbytes + len(JF_TAIL)
            else:
                self._store_frame(vals, self.time_offset + t)
                with self.raw_lock:
                    self.raw_chunks.append((time.time(), vals.tobytes() + JF_TAIL))
                self.rx_bytes += vals.nbytes + len(JF_TAIL)
            next_t += 1.0 / self.rate
            if next_t < now - 0.2:
                next_t = now


# ----------------------------------------------------------------------------
# 右侧通道行
# ----------------------------------------------------------------------------
class DecimalAxis(pg.AxisItem):
    def tickStrings(self, values, scale, spacing):
        if not spacing or not math.isfinite(spacing):
            return [f"{value:g}" for value in values]
        digits = max(0, min(12, math.ceil(-math.log10(abs(spacing))) + 1))
        return [
            f"{value:.{min(12, max(2, digits + math.floor(math.log10(abs(value)))))}e}"
            if value and (abs(value) < 1e-4 or abs(value) >= 1e5)
            else (f"{value:.{digits}f}".rstrip("0").rstrip(".") if digits and abs(value) >= 0.5 * 10**-digits
                  else f"{value:.0f}")
            for value in values
        ]


class PlotNumberEdit(QtWidgets.QDoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setAccelerated(False)

    def textFromValue(self, value):
        text = self.locale().toString(value, "f", self.decimals())
        return text.rstrip("0").removesuffix(self.locale().decimalPoint()) if self.decimals() else text


PANEL_MIME = "application/x-infinilog-panel"


class PanelGrip(QtWidgets.QToolButton):
    def mousePressEvent(self, event):
        self.drag_origin = event.position()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & QtCore.Qt.MouseButton.LeftButton and
                (event.position() - self.drag_origin).manhattanLength() >= QtWidgets.QApplication.startDragDistance()):
            drag = QtGui.QDrag(self.panel)
            data = QtCore.QMimeData()
            data.setData(PANEL_MIME, b"1")
            drag.setMimeData(data)
            drag.exec(QtCore.Qt.DropAction.MoveAction)
            self.setDown(False)
        else:
            super().mouseMoveEvent(event)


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
        self.value.setFixedWidth(68)
        self.value.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.value.setStyleSheet("color:#9fb3c8; font-family:Consolas,monospace;")

        self.check = QtWidgets.QCheckBox()
        self.check.setObjectName("rowCheck")
        self.check.setChecked(bool(visible))
        self.check.setToolTip(tr("在所有波形窗口中显示 / 隐藏"))
        self.check.toggled.connect(self._on_checked)

        lay.addWidget(self.swatch, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.value)
        lay.addWidget(self.check)

    def _set_swatch_color(self, color: str) -> None:
        self.swatch.setStyleSheet(
            f"QToolButton#channelSwatch {{ background: {color}; border: 0; border-radius: 0; "
            "padding: 0; min-width: 11px; max-width: 11px; min-height: 11px; max-height: 11px; }"
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.value.setVisible(event.size().width() >= 155)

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
        axes = {name: DecimalAxis(orientation=name) for name in ("bottom", "left", "top")}
        super().__init__(parent=parent, axisItems=axes)
        for axis in axes.values():
            axis.enableAutoSIPrefix(False)
        self._grid_on = True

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
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta == 0:
            event.ignore()
            return
        factor = 0.8 if delta > 0 else 1.25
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
        if zoom_x:
            width = (x1 - x0) * factor
            vb.setXRange(cx - width / 2.0, cx + width / 2.0, padding=0)
        if zoom_y:
            height = (y1 - y0) * factor
            vb.setYRange(cy - height / 2.0, cy + height / 2.0, padding=0)
        self.zoomed.emit(zoom_x, zoom_y)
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
        self.showGrid(x=bool(enabled), y=bool(enabled), alpha=0.18 if enabled else 0.0)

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
        self.bar_channels = set(self.line_channels)
        self._bar_render_key = None
        self.channel_names: list[str] = []
        self.channel_colors: list[str] = []
        self.channel_visible: list[bool] = []
        self.curves: dict[int, pg.PlotCurveItem] = {}
        self.readout_items: dict[int, pg.TextItem] = {}
        self.menu_actions: list[QtGui.QAction] = []
        self.menu_checks: list[QtWidgets.QCheckBox] = []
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
        self.setObjectName("panelCard")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
        self.setAcceptDrops(True)
        self._build_ui(title, auto_y, follow, readout, crosshair)

    # ------------------------------------------------------------------ UI
    def _build_ui(self, title: str, auto_y: bool, follow: bool, readout: bool, crosshair: bool) -> None:
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(6, 5, 6, 6)
        v.setSpacing(3)

        header = QtWidgets.QWidget()
        header.setObjectName("plotHeader")
        header.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.header_grid = QtWidgets.QGridLayout(header)
        self.header_grid.setContentsMargins(0, 0, 0, 0)
        self.header_grid.setSpacing(5)
        v.addWidget(header)
        title_group, action_group, option_group, cursor_group = [QtWidgets.QWidget() for _ in range(4)]
        bar, actions, bar2, cursors = [
            QtWidgets.QHBoxLayout(group) for group in (title_group, action_group, option_group, cursor_group)
        ]
        for row in (bar, actions, bar2, cursors):
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)

        grip = PanelGrip()
        grip.panel = self
        grip.setText("⠿")
        grip.setToolTip(tr("拖到另一幅波形交换位置", "Drag onto another plot to swap"))
        bar.addWidget(grip)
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
        self.channel_btn.setMenu(self.channel_menu)
        bar.addWidget(self.channel_btn)

        self.count_label = QtWidgets.QLabel("0/0")
        self.count_label.setStyleSheet("color:#7d8fa3;")
        bar.addWidget(self.count_label)


        self.fit_btn = QtWidgets.QToolButton()
        self.fit_btn.setObjectName("plotAction")
        self.fit_btn.setIcon(self.plot_action_icon("fit"))
        self.fit_btn.setAccessibleName(tr("自适应"))
        self.fit_btn.setToolTip(tr("只按当前窗口内的数据缩放 Y（不改 X）"))
        self.fit_btn.clicked.connect(self.fit)
        actions.addWidget(self.fit_btn)

        self.new_btn = QtWidgets.QToolButton()
        self.new_btn.setObjectName("plotAction")
        self.new_btn.setIcon(self.plot_action_icon("add"))
        self.new_btn.setAccessibleName(tr("新建波形窗口", "Add plot"))
        self.new_btn.setToolTip(tr("在它后面新建子窗口"))
        self.new_btn.clicked.connect(self.new_requested.emit)
        actions.addWidget(self.new_btn)

        self.max_btn = QtWidgets.QToolButton()
        self.max_btn.setObjectName("plotAction")
        self.max_btn.setIcon(self.plot_action_icon("expand"))
        self.max_btn.setAccessibleName(tr("全屏"))
        self.max_btn.setToolTip(tr("全屏", "Full screen"))
        self.max_btn.clicked.connect(self.maximize_requested.emit)
        actions.addWidget(self.max_btn)

        self.close_btn = QtWidgets.QToolButton()
        self.close_btn.setObjectName("plotAction")
        self.close_btn.setIcon(self.plot_action_icon("close"))
        self.close_btn.setAccessibleName(tr("关闭波形窗口", "Close plot"))
        self.close_btn.setToolTip(tr("关闭这个波形窗口"))
        self.close_btn.clicked.connect(self.close_requested.emit)
        actions.addWidget(self.close_btn)
        for button in (self.fit_btn, self.new_btn, self.max_btn, self.close_btn):
            button.setIconSize(QtCore.QSize(16, 16))
            button.setFixedSize(30, 28)
        self.auto_y = QtWidgets.QCheckBox(tr("自动 Y"))
        self.auto_y.setChecked(bool(auto_y))
        self.auto_y.toggled.connect(self._on_auto_y)
        bar2.addWidget(self.auto_y)

        self.follow = QtWidgets.QCheckBox(tr("跟随最新"))
        self.follow.setChecked(bool(follow))
        self.follow_width = None
        self.follow.toggled.connect(self._remember_follow_width)
        self.follow.toggled.connect(lambda _: self.changed.emit())
        bar2.addWidget(self.follow)

        self.readout = QtWidgets.QCheckBox(tr("末端读数"))
        self.readout.setToolTip(tr("在每条曲线右端显示通道名和当前值"))
        self.readout.setChecked(bool(readout))
        self.readout.toggled.connect(self._on_readout_toggled)
        cursors.addWidget(self.readout)

        self.crosshair = QtWidgets.QCheckBox(tr("十字光标"))
        self.crosshair.setToolTip(tr("鼠标移动时显示 X/Y 虚线，并在左上角显示坐标"))
        self.crosshair.setChecked(bool(crosshair))
        self.crosshair.toggled.connect(self._on_crosshair_toggled)
        cursors.addWidget(self.crosshair)
        self.header_groups = ((title_group, action_group), (option_group, cursor_group))
        self.header_mode = None
        self._layout_header(self.width() - 12)

        self.plot = ChinesePlotWidget()
        self.plot.marker_requested.connect(self.marker_requested)
        self.plot.auto_y_requested.connect(self.auto_y.setChecked)
        self.plot.zoomed.connect(self._on_zoomed)
        self.plot.range_fit_requested.connect(self._fit_region)
        self.plot.range_toggle_requested.connect(self._toggle_region)
        self.plot.setBackground("#0b1016")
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
        self.plot.showGrid(x=True, y=True, alpha=0.18)
        self.plot.setLabel("bottom", tr("时间"), units="s")
        self.plot.setLabel("left", tr("数值"))
        self.plot.setMouseEnabled(x=True, y=True)
        self.plot.setXRange(0, 10, padding=0)
        self.time_slider = TimeRangeSlider()
        self.time_slider.setAccessibleName(tr("历史位置", "History position"))
        self.time_slider.setToolTip(tr("滑条全长对应历史缓冲设置。点击或拖动定位，End 跳到最新。",
                                       "The track spans the configured history. Click or drag to seek. End jumps to live."))
        self.time_slider.range_edited.connect(self.set_time_view)
        self.time_scale = PlotNumberEdit()
        self.time_scale.setObjectName("timeScale")
        self.time_scale.setFixedWidth(76)
        self.time_scale.setDecimals(6)
        self.time_scale.setRange(0.000001, 3600.0)
        self.time_scale.setSuffix(" s")
        self.time_scale.setSingleStep(0.1)
        self.time_scale.setValue(10)
        self.time_scale.setKeyboardTracking(False)
        self.time_scale.valueChanged.connect(self.set_time_span)
        self.time_scale.setToolTip(tr("输入 X 轴时间窗宽度", "Enter the X-axis time span"))
        self.plot.getViewBox().sigXRangeChanged.connect(self._show_time_span)
        self.plot.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.PanMode)
        # 右键拖动在 pyqtgraph 默认是缩放；这里改成不响应，右键只保留菜单
        vb = self.plot.getPlotItem().getViewBox()
        original_drag = vb.mouseDragEvent

        def pan_only(ev, axis=None):
            if ev.button() == QtCore.Qt.MouseButton.RightButton:
                ev.ignore()
                return
            if ev.button() == QtCore.Qt.MouseButton.LeftButton:
                self._cancel_follow()
            return original_drag(ev, axis)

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
        try:
            self.legend.setBrush(pg.mkBrush(12, 18, 26, 210))
            self.legend.setPen(pg.mkPen("#2a3a4b"))
        except Exception:
            pass

        cross_pen = pg.mkPen("#7d8fa3", width=1, style=QtCore.Qt.PenStyle.DashLine)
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
        navigator.setSpacing(10)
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
        if math.isfinite(span) and not self.time_scale.lineEdit().isModified():
            with QtCore.QSignalBlocker(self.time_scale):
                self.time_scale.setValue(span)

    def _remember_follow_width(self, enabled):
        if enabled:
            start, end = self.plot.viewRange()[0]
            self.follow_width = end - start

    def apply_theme(self, studio):
        self.frosted = studio
        self.update()
        self.plot.setBackground("#101214" if studio else "#0b1016")
        self.time_slider.accent = QtGui.QColor("#779FDF")
        self.region.setBrush(pg.mkBrush(119, 159, 223, 38))
        for handle in self.region.lines:
            handle.setPen(pg.mkPen("#779FDF"))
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
                alignment = QtCore.Qt.AlignmentFlag.AlignRight if i == 0 else QtCore.Qt.AlignmentFlag.AlignLeft
                self.header_grid.addWidget(right, row, 1, alignment)
                row += 1
            else:
                self.header_grid.addWidget(left, row, 0, 1, 2, QtCore.Qt.AlignmentFlag.AlignLeft)
                self.header_grid.addWidget(right, row + 1, 0, 1, 2, QtCore.Qt.AlignmentFlag.AlignLeft)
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

    def update_auto_y(self, now=None):
        if not self.auto_y.isChecked():
            return
        now = time.perf_counter() if now is None else now
        if now < self._next_y_update:
            return
        self._next_y_update = now + 0.12
        bounds = []
        for curve in self.curves.values():
            if curve.isVisible():
                low, high = curve.dataBounds(1)
                if low is not None and high is not None and math.isfinite(low) and math.isfinite(high):
                    bounds.append((low, high))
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

    def _on_crosshair_toggled(self, enabled: bool) -> None:
        if not enabled:
            self._hide_crosshair()
        self.changed.emit()

    def _hide_crosshair(self) -> None:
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
        self.snap_enabled = bool(enabled)
        self.snap_px = max(4, min(60, int(px)))
        self.snap_near_point = bool(near_point)
        self.snap_mode = mode if mode in ("point", "all") else "point"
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
        if not self.crosshair.isChecked():
            return
        if not self.plot.sceneBoundingRect().contains(scene_pos):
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
            self.cross_v.setPos(x)
            self.cross_v.setVisible(True)
            self.cross_h.setVisible(False)
            if pts:
                text = f"X = {x:.3f} s"
                for name, _, value in pts:
                    text += f"\n{name}  {value:.4g}"
                self.snap_dot.setData([q[1] for q in pts], [q[2] for q in pts])
                self.snap_dot.setVisible(True)
            else:
                text = f"X = {x:.3f} s"
                self.snap_dot.setVisible(False)
                self.snap_dot.setData([], [])
            self.cursor_text.setText(text)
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
            text = f"{name}\n{tr('时间')} {x:.3f} s   {tr('数值')} {value:.4g}"
            self.snap_dot.setData([x], [y])
            self.snap_dot.setVisible(True)
        else:
            x, y = float(p.x()), float(p.y())
            text = f"{tr('时间')} {x:.3f} s   {tr('数值')} {y:.4g}"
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

    def _cancel_follow(self) -> None:
        # 拖动是否取消“跟随最新”由设置决定
        if self.auto_unfollow_drag and self.follow.isChecked():
            self.follow.blockSignals(True)
            self.follow.setChecked(False)
            self.follow.blockSignals(False)
            self.changed.emit()

    def _on_readout_toggled(self, enabled: bool) -> None:
        if not enabled:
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

    @staticmethod
    def plot_action_icon(action):
        pixmap = QtGui.QPixmap(32, 32)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor("#b7c9e2"), 1.55)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        if action in ("add", "close"):
            segments = ((2, 8, 14, 8), (8, 2, 8, 14)) if action == "add" else ((3.5, 3.5, 12.5, 12.5), (3.5, 12.5, 12.5, 3.5))
            for x0, y0, x1, y1 in segments:
                painter.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(x1, y1))
            painter.end()
            return QtGui.QIcon(pixmap)
        for x, y, dx, dy in ((2, 2, 1, 1), (14, 2, -1, 1), (2, 14, 1, -1), (14, 14, -1, -1)):
            if action == "restore":
                x, y, dx, dy = x + dx * 4, y + dy * 4, -dx, -dy
            painter.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + dx * 4, y))
            painter.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x, y + dy * 4))
        if action == "fit":
            painter.drawLine(QtCore.QPointF(8, 4), QtCore.QPointF(8, 12))
            for y, dy in ((4, 1), (12, -1)):
                painter.drawLine(QtCore.QPointF(8, y), QtCore.QPointF(6, y + 2 * dy))
                painter.drawLine(QtCore.QPointF(8, y), QtCore.QPointF(10, y + 2 * dy))
        painter.end()
        return QtGui.QIcon(pixmap)

    @property
    def channel_indices(self):
        return self.line_channels | self.bar_channels

    def _update_bar_controls(self, visible=None):
        visible = self.channel_visible if visible is None else visible
        enabled = any(i < len(visible) and visible[i] for i in self.bar_channels)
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
        indices = [i for i in sorted(self.bar_channels) if i < len(values) and visible[i]]
        left, right = interval
        width = (right - left) / max(len(indices), 1)
        slots = [left + (n + 0.5) * width for n in range(len(indices))]
        center = self.bar_center.value()
        key = (interval, center, tuple((i, float(values[i]), self.channel_names[i], self.channel_colors[i]) for i in indices))
        if key == self._bar_render_key:
            return
        self._bar_render_key = key
        xs, heights, colors = [], [], []
        while len(self.bar_labels) < len(indices):
            label = pg.TextItem(anchor=(0.5, 1))
            self.plot.addItem(label, ignoreBounds=True)
            self.bar_labels.append(label)
        for n, (x, channel) in enumerate(zip(slots, indices)):
            label = self.bar_labels[n]
            value = float(values[channel])
            label.setColor(self.channel_colors[channel])
            label.setText(f"{value:.6g}" if math.isfinite(value) else "—")
            label.setPos(x, max(center, value) if math.isfinite(value) else center)
            label.show()
            if math.isfinite(value):
                xs.append(x)
                heights.append(value - center)
                color = QtGui.QColor(self.channel_colors[channel])
                color.setAlpha(85)
                colors.append(pg.mkBrush(color))
        for label in self.bar_labels[len(indices):]:
            label.hide()
        self.bars.setOpts(x=xs, y0=center, height=heights, width=0.78 * width, brushes=colors)
        self.bar_midline.setValue(center)
        if xs:
            self.bar_bounds.setData([xs[0], xs[-1]], [center, center])
        else:
            self.bar_bounds.setData([], [])
        self.plot.getAxis("top").setTicks([[(x, self.channel_names[channel]) for x, channel in zip(slots, indices)],
                                           [(left + n * width, "") for n in range(len(indices) + 1)]])

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(CHANNEL_MIME) or event.mimeData().hasFormat(PANEL_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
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
        self.max_btn.setIcon(self.plot_action_icon("restore" if active else "expand"))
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
        self._rebuild_menu()
        self._rebuild_curves()
        self._update_bar_controls()
        self._update_count()

    def _rebuild_menu(self) -> None:
        self.channel_menu.clear()
        self.menu_actions = []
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
            self.menu_actions.append(act)
            self.menu_checks.append(name)
        self.channel_menu.addSeparator()
        all_act = self.channel_menu.addAction(tr("全选"))
        all_act.triggered.connect(lambda: self.select_channels(range(n)))
        none_act = self.channel_menu.addAction(tr("清空"))
        none_act.triggered.connect(lambda: self.select_channels([]))
        first_act = self.channel_menu.addAction(tr("前 4 路"))
        first_act.triggered.connect(lambda: self.select_channels(range(min(4, n))))
        self.channel_btn.setText(tr("通道 {}", "Channels {}").format(len(self.channel_indices)))

    def _toggle_channel(self, index: int, checked: bool, line: bool) -> None:
        target = self.line_channels if line else self.bar_channels
        if checked:
            target.add(index)
        else:
            target.discard(index)
        self.channel_btn.setText(tr("通道 {}", "Channels {}").format(len(self.channel_indices)))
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
        self.bar_channels = (self.bar_channels & selected) | added
        self._rebuild_menu()
        self._rebuild_curves()
        self._update_bar_controls()
        self._update_count()
        self.changed.emit()

    def _update_count(self) -> None:
        n = len(self.channel_names)
        self.count_label.setText(f"{sum(0 <= i < n for i in self.channel_indices)}/{n}")
        self._layout_header(self.width() - 12)

    def _rebuild_curves(self) -> None:
        self._display_ts = None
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
            curve = pg.PlotCurveItem(pen=pg.mkPen(color, width=1.25), connect="finite")
            self.plot.addItem(curve)
            if idx < len(self.channel_visible):
                curve.setVisible(bool(self.channel_visible[idx]))
            self.curves[idx] = curve

            label = pg.TextItem(
                "",
                color=color,
                anchor=(1, 0.5),
                fill=pg.mkBrush(10, 16, 22, 190),
                border=pg.mkPen(color, width=1),
            )
            label.setZValue(100)
            ignore_auto_range(label)
            try:
                label.setFont(QtGui.QFont("Microsoft YaHei UI", 8))
            except Exception:
                pass
            label.setVisible(False)
            self.plot.addItem(label)
            self.readout_items[idx] = label
        self._rebuild_legend()

    def _rebuild_legend(self) -> None:
        try:
            self.legend.clear()
            for idx, curve in self.curves.items():
                name = self.channel_names[idx] if idx < len(self.channel_names) else tr("通道{}", "Channel {}").format(idx + 1)
                self.legend.addItem(curve, name)
            self.legend.setVisible(not self.bar_channels
                                   and 0 < len(self.curves) <= 8 and not self.readout.isChecked())
        except Exception:
            pass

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
    ) -> None:
        if ts is None or not ts.size or data is None:
            return
        last_t = float(ts[0, -1] if ts.ndim == 2 else ts[-1])
        antialias = ts.shape[-1] * len(self.curves) <= 4500
        for idx, curve in self.curves.items():
            row = idx if channel_rows is None else channel_rows.get(idx, data.shape[0])
            if row >= data.shape[0] or idx >= len(visible) or not visible[idx]:
                curve.setVisible(False)
                continue
            if self._display_ts is not ts or not curve.isVisible():
                curve.setVisible(True)
                curve.setData(ts[row] if ts.ndim == 2 else ts, data[row], connect="finite", antialias=antialias)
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
            if now - self._last_readout >= 0.2:
                self._last_readout = now
                self._update_readouts(last_t, data, visible, channel_rows)
        else:
            for item in self.readout_items.values():
                item.setVisible(False)

    def _update_readouts(self, last_t: float, data: np.ndarray, visible: list[bool], channel_rows=None) -> None:
        x0, x1 = self.plot.viewRange()[0]
        y0, y1 = self.plot.viewRange()[1]
        x = x1 - (x1 - x0) * 0.004
        rows = channel_rows if channel_rows is not None else {i: i for i in range(data.shape[0])}
        indices = [i for i in sorted(self.curves) if i in rows and i < len(visible) and visible[i]]
        spacing = (y1 - y0) / max(len(indices), self.plot.height() / 22, 1)
        for item in self.readout_items.values():
            item.hide()
        for slot, idx in enumerate(indices):
            item = self.readout_items[idx]
            value = float(data[rows[idx], -1])
            label = f"{value:.4g}" if math.isfinite(value) else "—"
            item.setText(f"{self.channel_names[idx]} {label}")
            item.setPos(x, y1 - spacing * (slot + 0.5))
            item.show()

    def fit(self) -> None:
        """只按当前窗口内、当前窗口所选通道的数据缩放 Y，不改 X。"""
        vb = self.plot.getPlotItem().getViewBox()
        x0, x1 = vb.viewRange()[0]
        ymin = None
        ymax = None
        for idx, curve in self.curves.items():
            if idx >= len(self.channel_visible) or not self.channel_visible[idx]:
                continue
            x, y = curve.getData()
            if x is None or y is None or len(x) < 1:
                continue
            x = np.asarray(x)
            y = np.asarray(y)
            mask = (x >= x0) & (x <= x1)
            if not bool(np.any(mask)):
                continue
            yy = y[mask]
            yy = yy[np.isfinite(yy)]
            if yy.size < 1:
                continue
            lo = float(np.min(yy))
            hi = float(np.max(yy))
            ymin = lo if ymin is None else min(ymin, lo)
            ymax = hi if ymax is None else max(ymax, hi)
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
        if reset_slider:
            self.time_slider.sync((0.0, 0.0), (0.0, 0.0))
        self.sample_lookup = None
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
            "line_channels": sorted(self.line_channels),
            "bar_channels": sorted(self.bar_channels),
            "bar_center": self.bar_center.value(),
            "channels": sorted(int(i) for i in self.channel_indices),
            "auto_y": bool(self.auto_y.isChecked()),
            "follow": bool(self.follow.isChecked()),
            "readout": bool(self.readout.isChecked()),
            "crosshair": bool(self.crosshair.isChecked()),
        }


class BottomResizeHandle(QtWidgets.QWidget):
    def __init__(self, on_start, on_delta, on_end=None, parent=None):
        super().__init__(parent)
        self._start_y = 0.0
        self._dragging = False
        self._on_start = on_start
        self._on_delta = on_delta
        self._on_end = on_end
        self.setObjectName("bottomResize")
        self.setFixedHeight(9)
        self.setCursor(QtCore.Qt.CursorShape.SizeVerCursor)
        self.setToolTip(tr("拖动调整最下方子窗口高度"))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_y = event.globalPosition().y()
            if self._on_start:
                self._on_start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._on_delta(int(event.globalPosition().y() - self._start_y))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._dragging = False
            if self._on_end:
                self._on_end()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        bg = "#2f81f7" if self.underMouse() else "#16222e"
        painter.fillRect(self.rect(), QtGui.QColor(bg))
        painter.setPen(QtGui.QPen(QtGui.QColor("#2b3d50"), 1))
        painter.drawLine(0, 0, self.width(), 0)
        if not self.underMouse():
            painter.setPen(QtGui.QPen(QtGui.QColor("#3b5064"), 2))
            cy = self.height() // 2
            for x in range(16, self.width(), 28):
                painter.drawPoint(x, cy)
        painter.end()

GUIDE = (
    ("connection", "连接与采集", "Connection and capture",
     "先选端口、波特率和协议，再点连接。列表默认只显示 USB，蓝牙和虚拟端口可通过「显示所有串口」查看。JustFloat 用于浮点帧，FireWater 用于 CSV 文本，RawData 用于查看字节。无设备时点「演示数据」。停止接收会丢弃这段时间的数据，冻结画面则继续接收和录制。",
     "Select a port, bitrate and protocol, then Connect. Show all ports includes Bluetooth and virtual serial ports. Use JustFloat for floating-point frames, FireWater for CSV text, and RawData for bytes. Demo works without hardware. Stop receiving discards new input; Freeze keeps acquisition and recording running."),
    ("navigation", "工作台与模板", "Workbenches and templates",
     "顶部在波形工作台 INFINILOG 和 CAN 工作台 INFINICAN 间切换。「工作区工具」可同步当前页的时间轴、全部跟随、导出缓冲 CSV，以及保存或载入通道和工作区模板。模板可用于快速恢复常用布局。",
     "Switch between INFINILOG and INFINICAN at the top. Workspace tools synchronizes the current tab, follows live in all plots, exports buffered CSV, and saves or loads channel and workspace templates."),
    ("plots", "波形、柱形与时间导航", "Plots, bars and time navigation",
     "点 + 新建工作区或图卡，双击工作区页签重命名。拖动图卡标题栏的拖柄可交换位置。下方输入时间窗长度，拖动滑条回看历史。重新开启跟随会保留时间窗宽度。在「通道」菜单分别勾选曲线和柱形，可同时显示曲线和视窗右端读数；上方为通道名，下方仍是时间。中线可设置柱形基准。右键波形可选择时间段并导出。",
     "Use + for new workspaces and plots, double-click a tab to rename it, and drag plot grips to swap positions. Type a time span and drag the navigator to inspect history. Follow preserves span. The Channel menu selects lines and bars independently; bars show the right-edge sample; Baseline sets the bar origin. Right-click a plot to select and export a time range."),
    ("channels", "通道数据", "Channel data",
     "从右侧拖动通道名或数值到某张图，双击名称可编辑。点击小色块换色，勾选框控制全局显示。窄窗口用顶部「通道」打开右栏。清空采样会保留各图卡的通道选择。",
     "Drag a channel name or value into a plot, double-click to rename, click a swatch to recolor, and use the checkbox for global visibility. On small windows, Channels opens the right panel. Clearing samples keeps selections."),
    ("markers", "标记与定位", "Markers and navigation",
     "默认 Ctrl+左键在波形中添加标记。左侧书签按钮可查看和删除标记，也可切换标记线或名称的显示。",
     "Ctrl+click marks a plot time. The left bookmark panel lists markers and controls marker lines and labels."),
    ("commands", "命令预设", "Command presets",
     "左侧命令页保存常用发送命令，可将预设载入终端或直接发送。命令可分组，支持文本、十六进制和行尾设置。",
     "Save and group frequent commands here, then load them into the terminal or send them directly. Presets support text, hex and line endings."),
    ("terminal", "串口终端与 CSV", "Serial terminal and CSV",
     "底部终端显示 RX、TX 和 AI TX，可切换文本或十六进制。发送前可选择行尾和转义。录制 CSV 会逐帧写盘，结束录制后完成文件。历史恢复和缓冲导出适用于已经采到的数据。",
     "The terminal labels RX, TX and AI TX and supports text and hex. Set line endings or escapes before sending. CSV recording streams frames to disk and finalizes when stopped. Restore and export captured samples from history."),
    ("ai_settings", "AI 接口与授权", "AI interface and permissions",
     "在左侧 AI 设置开启本机接口，再复制请求示例。读取、配置接管和发送预设分别受控。",
     "Start the local API from AI settings and copy a request example. Reading, control and preset sending have separate permissions."),
    ("ai", "AI 活动与结果", "AI activity and results",
     "底部 AI 活动可查看读取区间、命令参数、结果和分析摘要，也能复制 JSON。",
     "AI activity shows read ranges, command parameters, results and analysis, and can copy JSON."),
    ("can", "CAN 分析", "CAN analysis",
     "在 INFINICAN 刷新设备、选择适配器并开始分析。可查看 CAN 或 CAN FD 的 ID、DLC、载荷和估算负载。默认沿用设备速率。设备被其他程序占用时，先释放再刷新。",
     "Refresh devices in INFINICAN, select the adapter and start capture. Inspect IDs, DLC, payload and estimated load. The default is the adapter's current bitrate. Release the adapter from other tools before refreshing."),
    ("settings", "使用说明与重看引导", "Help and replaying this guide",
     "左下角设置可调整语言、主题、刷新率、吸附和快捷键。点左下角「?」打开使用说明，再点窗口底部「重新体验新手引导」。端口不可用时检查占用，崩溃后可在程序目录找 infinilog_crash.log。",
     "Use the lower-left settings for language, themes, refresh, snap and shortcuts. Help reopens this guide. Check port ownership if unavailable. Look for infinilog_crash.log beside the executable after a crash."),
)

SHORTCUTS = (
    ("marker", "标记最新采样", "Mark latest sample", "Ctrl+M"),
    ("auto_y", "自动 Y 轴", "Auto Y", "Alt+Y"),
    ("follow", "跟随最新", "Follow latest", "Alt+F"),
    ("snap", "吸附波形", "Snap to waveform", "Alt+S"),
    ("crosshair", "十字光标", "Crosshair", ""),
    ("readout", "末端读数", "End readout", ""),
    ("fit_btn", "自适应 Y 轴", "Fit Y axis", ""),
    ("pause_btn", "冻结或恢复画面", "Freeze or resume plots", ""),
    ("follow_all", "全部跟随最新", "Follow latest in all plots", ""),
)
MARKER_MODIFIERS = (
    ("Ctrl", QtCore.Qt.KeyboardModifier.ControlModifier),
    ("Shift", QtCore.Qt.KeyboardModifier.ShiftModifier),
    ("Alt", QtCore.Qt.KeyboardModifier.AltModifier),
    ("Disabled", None),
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
        for _, zh, en, _, _ in GUIDE:
            topics.addItem(tr(zh, en))

        def show_topic(index):
            if index < 0:
                return
            _, zh, en, body_zh, body_en = GUIDE[index]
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
        self.card.setStyleSheet("QFrame { background:#202b3b; border:1px solid #779fdf; border-radius:8px; }"
                                "QLabel { border:0; background:transparent; }")
        layout = QtWidgets.QVBoxLayout(self.card)
        self.heading = QtWidgets.QLabel()
        self.heading.setStyleSheet("color:#a9caff;font-size:15pt;font-weight:600")
        self.body = QtWidgets.QLabel()
        self.body.setWordWrap(True)
        layout.addWidget(self.heading)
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
        m.bottom_tabs.setCurrentIndex(bottom)
        m.channel_panel_override = override
        m._update_channel_sidebar()
        self.hide()
        self.completed.emit(remember)
        self.deleteLater()

    def _move(self, delta):
        if self.step + delta == len(GUIDE):
            self._finish(True)
        elif self.step + delta >= 0:
            self.step += delta
            self._render()

    def _render(self):
        region, title, en_title, zh, en = GUIDE[self.step]
        m = self.main
        # Preview the CAN page without activating a device scan.
        with QtCore.QSignalBlocker(m.workbench_tabs):
            m.workbench_tabs.setCurrentIndex(int(region == "can"))
        m.center_pages.setCurrentIndex(int(region == "can"))
        m.channel_panel_override = True if region == "channels" else self.old_state[3]
        m._update_channel_sidebar()
        sidebar_steps = {"connection": 0, "commands": 1, "markers": 2, "ai_settings": 3, "ai": 3}
        if region in sidebar_steps:
            m.sidebar.setCurrentIndex(sidebar_steps[region])
        m.bottom_tabs.setCurrentIndex(int(region == "ai"))
        self.target = {
            "connection": m.left_scroll, "navigation": m.workbench_tabs, "plots": m.workspace_tabs,
            "channels": m.right_sidebar, "markers": m.sidebar, "commands": m.sidebar,
            "ai_settings": m.sidebar, "terminal": m.bottom_tabs,
            "ai": m.bottom_tabs, "can": m.can_panel, "settings": m.help_btn,
        }[region]
        self.target.setAccessibleName(tr(title, en_title))
        self.heading.setText(f"{self.step + 1}/{len(GUIDE)}  {tr(title, en_title)}")
        self.body.setText(tr(zh, en))
        self.back.setEnabled(self.step > 0)
        self.next_button.setText(tr("完成", "Finish") if self.step + 1 == len(GUIDE) else tr("下一步", "Next"))
        QtCore.QTimer.singleShot(0, self._reposition)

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
        self.card.setFixedWidth(max(280, min(440, self.width() - 24)))
        self.card.adjustSize()
        target = self._highlight()
        width, height = self.card.width(), self.card.height()
        candidates = ((target.right() + 12, target.top()), (target.left() - width - 12, target.top()),
                      (target.left(), target.bottom() + 12), (target.left(), target.top() - height - 12))
        area = self.rect().adjusted(8, 8, -8, -8)
        for x, y in candidates:
            x = max(area.left(), min(x, area.right() - width))
            y = max(area.top(), min(y, area.bottom() - height))
            card = QtCore.QRect(x, y, width, height)
            if not card.intersects(target):
                break
        else:
            x = max(8, self.width() - width - 12)
            y = max(8, self.height() - height - 12)
        self.card.move(x, y)
        self.update()

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        highlight = QtCore.QRectF(self._highlight())
        mask = QtGui.QPainterPath()
        mask.addRect(QtCore.QRectF(self.rect()))
        mask.addRoundedRect(highlight, 6, 6)
        painter.fillPath(mask, QtGui.QColor(12, 24, 42, 155))
        painter.setPen(QtGui.QPen(QtGui.QColor("#93b9fa"), 2))
        painter.drawRoundedRect(highlight, 6, 6)


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, main, parent=None, section_name=""):
        super().__init__(parent or main)
        self.main = main
        self.setWindowTitle(tr("通用设置"))
        self.resize(700, 510)

        lay = QtWidgets.QVBoxLayout(self)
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
        self.language_combo = QtWidgets.QComboBox()
        self.language_combo.addItem("简体中文", "zh")
        self.language_combo.addItem("English", "en")
        self.language_combo.setCurrentIndex(self.language_combo.findData(main.language))
        form.addRow(tr("语言（重启生效）"), self.language_combo)
        self.theme_combo = QtWidgets.QComboBox()
        self.theme_combo.addItem(tr("工作台"), "studio")
        self.theme_combo.addItem(tr("经典"), "classic")
        self.theme_combo.setCurrentIndex(self.theme_combo.findData(main.theme))
        form.addRow(tr("主题"), self.theme_combo)
        self.zoom_spin = QtWidgets.QSpinBox()
        self.zoom_spin.setRange(85, 140)
        self.zoom_spin.setSuffix(" %")
        self.zoom_spin.setValue(main.ui_zoom)
        form.addRow(tr("文字缩放"), self.zoom_spin)
        self.refresh_spin = QtWidgets.QSpinBox()
        self.refresh_spin.setRange(10, 60)
        self.refresh_spin.setSuffix(" fps")
        self.refresh_spin.setValue(main.refresh_rate)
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

        self.markers_cb = QtWidgets.QCheckBox(tr("显示标记"))
        self.markers_cb.setChecked(bool(main.show_markers))
        form.addRow(tr("标记"), self.markers_cb)

        self.labels_cb = QtWidgets.QCheckBox(tr("显示标记名称"))
        self.labels_cb.setChecked(bool(main.show_marker_labels))
        form.addRow(tr("标记名称"), self.labels_cb)

        self.raw_ts_cb = QtWidgets.QCheckBox(tr("原始数据时间戳"))
        self.raw_ts_cb.setChecked(bool(main.raw_ts.isChecked()))
        form.addRow(tr("时间戳"), self.raw_ts_cb)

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
        nav.setCurrentRow(can_page if section_name == "can" else 0)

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
        m.theme = self.theme_combo.currentData()
        m.ui_zoom = self.zoom_spin.value()
        m.refresh_rate = self.refresh_spin.value()
        m.timer.setInterval(round(1000 / m.refresh_rate))
        m._apply_style()
        m.window_spin.setValue(float(self.window_spin.value()))
        m.history_spin.setValue(float(self.history_spin.value()))
        m.save_history_enabled = bool(self.history_enabled_cb.isChecked())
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
        m._on_snap_changed()
        m._refresh_markers()
        m._schedule_save()
        self.accept()


class UpdateTask(QtCore.QThread):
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


class MainWindow(QtWidgets.QMainWindow):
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

        self.config_path = config_path or CONFIG_PATH
        if os.path.abspath(self.config_path) == os.path.abspath(CONFIG_PATH):
            self.history_path = HISTORY_PATH
        else:
            stem = os.path.splitext(os.path.basename(self.config_path))[0]
            self.history_path = os.path.join(_HERE, f"{stem}_history.npz")
        self._config_error = ""
        self._config_source_version = SCHEMA_VERSION
        try:
            self.cfg, self._config_source_version = read_settings(self.config_path)
        except FileNotFoundError:
            self.cfg = {}
        except (OSError, ValueError) as exc:
            self.cfg = {}
            self._config_error = str(exc)
        raw_shortcuts = self.cfg.get("shortcuts", {})
        self.shortcut_keys = {key: value for key, value in raw_shortcuts.items() if isinstance(value, str)} if isinstance(raw_shortcuts, dict) else {}
        self.marker_modifier = self.cfg.get("marker_modifier", "Ctrl")
        self.tutorial_seen = bool(self.cfg.get("tutorial_seen", False))
        self._shortcuts = []

        self.language = "en" if self.cfg.get("language") == "en" else "zh"
        set_language(self.language)
        self.setWindowTitle(tr("INFINILOG — 高性能串口示波器"))
        self.ui_zoom = self.cfg.get("ui_zoom", 100)
        if not isinstance(self.ui_zoom, int) or not 85 <= self.ui_zoom <= 140:
            self.ui_zoom = 100
        self.refresh_rate = self.cfg.get("refresh_rate", 25)
        if not isinstance(self.refresh_rate, int) or not 10 <= self.refresh_rate <= 60:
            self.refresh_rate = 25
        self.theme = self.cfg.get("theme", "studio")
        if self.theme not in ("classic", "studio"):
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
        self.snap_mode = str(self.cfg.get("snap_mode", "point"))
        if self.snap_mode not in ("point", "all"):
            self.snap_mode = "point"
        self.auto_unfollow_zoom = bool(self.cfg.get("auto_unfollow_zoom", True))
        self.auto_unfollow_drag = bool(self.cfg.get("auto_unfollow_drag", True))
        self.save_history_enabled = bool(self.cfg.get("save_history", True))
        self._skip_history_on_close = False

        self.buffer = ChannelBuffer(self.channel_count, CAPACITY)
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
        self._next_draw = 0.0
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

        self._build_ui()
        self._apply_style()
        self._refresh_ports()
        self._apply_config()
        self._refresh_markers()
        self._restore_geometry()
        if self._history_loaded:
            QtCore.QTimer.singleShot(0, self._update_plots_from_buffer)
        if self._history_loaded:
            self.state_label.setText(tr("已加载历史 · {} 点", "History loaded · {} samples").format(self.buffer.count))

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(round(1000 / self.refresh_rate))

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        shell = QtWidgets.QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        activity = QtWidgets.QFrame()
        activity.setObjectName("activityBar")
        rail = QtWidgets.QVBoxLayout(activity)
        rail.setContentsMargins(0, 4, 0, 4)
        rail.setSpacing(3)
        shell.addWidget(activity)
        workbench = WorkbenchSurface()
        root = QtWidgets.QVBoxLayout(workbench)
        root.setContentsMargins(5, 4, 5, 5)
        root.setSpacing(4)
        shell.addWidget(workbench, 1)

        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(4, 0, 4, 0)
        header.setSpacing(6)
        self.settings_btn = ActivityButton("settings", tr("设置"))
        self.settings_btn.clicked.connect(self._show_settings)
        self.help_btn = ActivityButton("help", tr("使用说明"))
        self.help_btn.clicked.connect(self._show_help)
        self.record_btn = QtWidgets.QPushButton(tr("开始录制 CSV"))
        self.record_btn.setToolTip(tr("录制收到的波形帧，结束后自动生成 CSV 文件"))
        self.record_btn.clicked.connect(self._toggle_recording)
        self.workbench_tabs = QtWidgets.QTabBar()
        self.workbench_tabs.addTab("INFINILOG")
        self.workbench_tabs.addTab("INFINICAN")
        header.addWidget(self.workbench_tabs)
        tools_btn = QtWidgets.QToolButton()
        tools_btn.setText(tr("工作区工具", "Workspace tools"))
        tools_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        tools_menu = QtWidgets.QMenu(tools_btn)
        self.sync_action = tools_menu.addAction(tr("同步时间轴", "Synchronize X axes"))
        self.sync_action.setCheckable(True)
        self.sync_action.setChecked(self.sync_x)
        self.sync_action.toggled.connect(self._set_sync_x)
        tools_menu.addAction(tr("全部跟随最新", "Follow live in all plots"), self._follow_all)
        tools_menu.addAction(tr("导出缓冲数据 CSV", "Export buffered CSV"), self._export_history_csv)
        tools_menu.addAction(tr("导出通道模板", "Export channel template"), lambda: self._template_file("channels", False))
        tools_menu.addAction(tr("切换通道模板", "Load channel template"), lambda: self._template_file("channels", True))
        tools_menu.addAction(tr("导出工作区模板", "Export workspace template"), lambda: self._template_file("workspaces", False))
        tools_menu.addAction(tr("切换工作区模板", "Load workspace template"), lambda: self._template_file("workspaces", True))
        tools_menu.addSeparator()
        tools_menu.addAction(tr("导入完整配置…", "Import complete settings…"), self._import_settings)
        tools_menu.addAction(tr("导出完整配置…", "Export complete settings…"), self._export_settings)
        tools_btn.setMenu(tools_menu)
        header.addWidget(tools_btn)
        self.update_task = None
        self.update_btn = QtWidgets.QToolButton()
        self.update_btn.setText(f"v{VERSION}")
        self.update_btn.setToolTip(tr("检查更新", "Check for updates"))
        if _FROZEN and sys.platform == "win32":
            update_menu = QtWidgets.QMenu(self.update_btn)
            update_menu.addAction(tr("检查更新", "Check for updates"), self._check_update)
            update_menu.addAction(tr("从本地 ZIP 更新", "Install local ZIP"), self._local_update)
            self.update_btn.setMenu(update_menu)
            self.update_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        header.addWidget(self.update_btn)
        header.addStretch(1)
        self.channel_panel_btn = QtWidgets.QToolButton()
        self.channel_panel_btn.setText(tr("通道"))
        self.channel_panel_btn.setCheckable(True)
        self.channel_panel_btn.toggled.connect(self._toggle_channel_sidebar)
        self.channel_panel_override = None
        header.addWidget(self.channel_panel_btn)
        self.fps_label = QtWidgets.QLabel(tr("0 帧/秒"))
        self.fps_label.setMinimumWidth(72)
        self.fps_label.setStyleSheet("color:#7d8fa3;")
        header.addWidget(self.fps_label)
        root.addLayout(header)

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
        self.can_panel = CanPanel(_HERE, self.cfg.get("can_library", ""))
        rates = self.cfg.get("can_rates")
        if isinstance(rates, list) and len(rates) == 2 and all(type(value) is int and 10000 <= value <= 8000000 for value in rates):
            self.can_panel.rate_override = tuple(rates)
        self.can_panel.settings.clicked.connect(lambda: SettingsDialog(self, section_name="can").exec())
        self.center_pages.addWidget(self.can_panel)
        self.right_sidebar = self._build_channel_panel()
        self.sidebar = QtWidgets.QStackedWidget()
        self.sidebar.addWidget(left)
        top_split.addWidget(self.sidebar)
        top_split.addWidget(self.center_pages)
        top_split.addWidget(self.right_sidebar)
        top_split.setStretchFactor(0, 0)
        top_split.setStretchFactor(1, 1)
        top_split.setStretchFactor(2, 0)
        top_split.setSizes([275, 950, 245])

        main_split.addWidget(top_split)
        self.bottom_tabs = self._build_bottom_tabs()
        self.sidebar.addWidget(self.command_presets)
        self.sidebar.addWidget(self.marker_page)
        self.sidebar.addWidget(self._scroll_bottom_page(self._build_ai_controls()))
        self.connection_btn = ActivityButton("connection", tr("连接设置", "Connection settings"))
        self.commands_btn = ActivityButton("commands", tr("命令"))
        self.markers_btn = ActivityButton("markers", tr("标记配置", "Markers"))
        self.ai_btn = ActivityButton("ai", tr("AI 设置", "AI settings"))
        self.sidebar_actions = QtWidgets.QButtonGroup(self)
        for index, button in enumerate((self.connection_btn, self.commands_btn, self.markers_btn, self.ai_btn)):
            button.setCheckable(True)
            self.sidebar_actions.addButton(button, index)
            rail.addWidget(button)
        self.connection_btn.setChecked(True)
        self.sidebar_actions.idClicked.connect(self.sidebar.setCurrentIndex)
        self.workbench_tabs.currentChanged.connect(self.center_pages.setCurrentIndex)
        self.workbench_tabs.currentChanged.connect(lambda _: self._update_channel_sidebar())
        self.workbench_tabs.currentChanged.connect(lambda index: self.can_panel.discover()
                                                    if index == 1 and not self.can_panel.devices.count() else None)
        self.workbench_tabs.currentChanged.connect(lambda index: tools_btn.setVisible(index == 0))
        self.bottom_tabs.currentChanged.connect(lambda index: self._update_ai_preview() if index == 1 else self._update_raw_view())
        rail.addStretch()
        for button in (self.settings_btn, self.help_btn):
            rail.addWidget(button)
        main_split.addWidget(self.bottom_tabs)
        main_split.setStretchFactor(0, 3)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([650, 245])
        root.addWidget(main_split)
        self.setCentralWidget(central)
        self._update_channel_sidebar()

        sb = self.statusBar()
        sb.setSizeGripEnabled(True)
        self.state_label = QtWidgets.QLabel(tr("未连接"))
        self.state_label.setStyleSheet("color:#8fa6b8;")
        self.rx_label = QtWidgets.QLabel(tr("接收 0 B"))
        self.tx_label = QtWidgets.QLabel(tr("发送 0 B"))
        self.frame_label = QtWidgets.QLabel(tr("帧 0"))
        self.drop_label = QtWidgets.QLabel(tr("重同步 0"))
        for lbl in (self.rx_label, self.tx_label, self.frame_label, self.drop_label):
            lbl.setStyleSheet("color:#7d8fa3; padding:0 8px;")
            sb.addPermanentWidget(lbl)
        sb.addWidget(self.state_label, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_channel_sidebar()

    def _toggle_channel_sidebar(self, visible):
        self.channel_panel_override = visible
        self._update_channel_sidebar()

    def _update_channel_sidebar(self):
        if not hasattr(self, "right_sidebar"):
            return
        waveform = self.workbench_tabs.currentIndex() == 0
        visible = self.channel_panel_override if self.channel_panel_override is not None else self.width() >= 720
        self.channel_panel_btn.setVisible(waveform)
        with QtCore.QSignalBlocker(self.channel_panel_btn):
            self.channel_panel_btn.setChecked(visible)
        self.right_sidebar.setVisible(waveform and visible)

    def _build_left_panel(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        panel.setObjectName("leftPanel")
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(2, 2, 2, 2)
        v.setSpacing(8)

        g1 = QtWidgets.QGroupBox(tr("连接"))
        f1 = QtWidgets.QFormLayout(g1)
        f1.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        f1.setContentsMargins(8, 8, 8, 8)

        self.port_combo = QtWidgets.QComboBox()
        self._remembered_port = str(self.cfg.get("port", ""))
        self.port_combo.activated.connect(self._remember_selected_port)
        self.port_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumContentsLength(8)
        self.refresh_btn = QtWidgets.QPushButton("↻")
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
        btn_row.addWidget(self.connection_lamp)
        btn_row.addWidget(self.connect_btn, 1)
        btn_row.addWidget(self.demo_btn, 1)
        f1.addRow(btn_row)
        v.addWidget(g1)

        g2 = QtWidgets.QGroupBox(tr("串口参数"))
        f2 = QtWidgets.QFormLayout(g2)
        f2.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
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
        self.budget_hint = QtWidgets.QLabel()
        self.budget_hint.setWordWrap(True)
        f2.addRow(self.budget_hint)
        for combo in (self.baud_combo, self.protocol_combo, self.databits_combo, self.parity_combo, self.stopbits_combo):
            combo.currentTextChanged.connect(self._update_baud_budget)
        self.sample_rate_spin.valueChanged.connect(self._update_baud_budget)
        v.addWidget(g2)

        g3 = QtWidgets.QGroupBox(tr("显示"))
        f3 = QtWidgets.QFormLayout(g3)
        f3.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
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
        self.snap_spin.setEnabled(bool(self.snap_enabled))
        self.snap_spin.valueChanged.connect(self._on_snap_changed)
        self.snap_mode_combo = QtWidgets.QComboBox()
        self.snap_mode_combo.addItem(tr("最近一点"), "point")
        self.snap_mode_combo.addItem(tr("X 轴全曲线"), "all")
        si = self.snap_mode_combo.findData(self.snap_mode)
        self.snap_mode_combo.setCurrentIndex(max(0, si))
        self.snap_mode_combo.currentIndexChanged.connect(self._on_snap_changed)
        f3.addRow(self.snap_cb)
        f3.addRow(tr("吸附范围"), self.snap_spin)
        f3.addRow(tr("模式"), self.snap_mode_combo)

        self.rx_pause_btn = QtWidgets.QPushButton(tr("停止接收"))
        self.rx_pause_btn.setCheckable(True)
        self.rx_pause_btn.setToolTip(
            tr("保持串口连接，暂停保存新收到的数据。", "Keep the port open while discarding incoming samples.")
        )
        self.rx_pause_btn.toggled.connect(self._on_rx_pause)
        self.rx_pause_btn.setEnabled(False)
        f3.addRow(self.rx_pause_btn)

        self.pause_btn = QtWidgets.QPushButton(tr("冻结画面"))
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._on_pause)
        self.pause_btn.setToolTip(tr("只冻结绘图刷新，串口和缓冲继续接收"))
        self.clear_btn = QtWidgets.QPushButton(tr("清空"))
        self.clear_btn.clicked.connect(self._clear_data)
        row2 = QtWidgets.QHBoxLayout()
        row2.addWidget(self.pause_btn)
        row2.addWidget(self.clear_btn)
        f3.addRow(row2)
        v.addWidget(g3)
        v.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        for group in (g1, g2, g3):
            group.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
            for widget in group.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindChildOption.FindDirectChildrenOnly):
                policy = widget.sizePolicy()
                policy.setVerticalPolicy(QtWidgets.QSizePolicy.Policy.Fixed)
                widget.setSizePolicy(policy)
        v.addStretch(1)
        return panel

    @property
    def panels(self) -> list[PlotPanel]:
        if 0 <= self.current_workspace < len(self.workspaces):
            return self.workspaces[self.current_workspace]["panels"]
        return []

    def _all_panels(self) -> list[PlotPanel]:
        return [p for ws in self.workspaces for p in ws["panels"]]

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
        v.setContentsMargins(2, 2, 2, 2)
        v.setSpacing(4)

        self.workspace_tabs = QtWidgets.QTabWidget()
        self.workspace_tabs.setObjectName("workspaceTabs")
        self.workspace_tabs.setDocumentMode(True)
        self.workspace_tabs.setStyleSheet(
            "QTabWidget::pane { border: 0; background: transparent; }"
            "QTabBar { border: 0; background: transparent; }"
        )
        self.workspace_tabs.setTabsClosable(False)
        self.workspace_tabs.tabBar().setExpanding(False)
        self.workspace_tabs.tabBar().setDrawBase(False)
        self.workspace_tabs.tabBar().setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.workspace_tabs.tabBar().customContextMenuRequested.connect(self._tab_context_menu)
        self.workspace_tabs.tabCloseRequested.connect(self._close_workspace)
        self.workspace_tabs.currentChanged.connect(self._switch_workspace)
        self.workspace_tabs.tabBarDoubleClicked.connect(self._rename_workspace)
        self.ws_add_btn = QtWidgets.QToolButton()
        self.ws_add_btn.setText("+")
        self.ws_add_btn.setObjectName("topIcon")
        self.ws_add_btn.setToolTip(tr("新建工作区"))
        self.ws_add_btn.setFixedSize(26, 26)
        self.ws_add_btn.clicked.connect(self._add_workspace)
        self.workspace_tabs.setCornerWidget(self.ws_add_btn, QtCore.Qt.Corner.TopRightCorner)
        v.addWidget(self.workspace_tabs, 1)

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
        layout_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        host = WorkbenchSurface()
        host.setObjectName("workspaceSurface")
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
            "page": page,
            "scroll": layout_scroll,
            "host": host,
            "layout": host_layout,
            "splitter": splitter,
            "panels": [],
            "maximized": None,
            "bottom_handle": None,
        }
        bottom_handle = BottomResizeHandle(
            lambda w=ws: self._bottom_resize_start(w),
            lambda delta, w=ws: self._bottom_resize_move(w, delta),
            parent=host,
        )
        ws["bottom_handle"] = bottom_handle
        host_layout.addWidget(bottom_handle, 0)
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
        panel.apply_theme(self.theme == "studio")
        baseline = cfg.get("bar_center", 0)
        if type(baseline) in (float, int) and -1e12 <= baseline <= 1e12:
            panel.bar_center.setValue(baseline)
        def restored(key, legacy_disabled):
            saved = cfg.get(key)
            if isinstance(saved, list):
                return {i for i in saved if type(i) is int and 0 <= i < MAX_CHANNELS}
            return set() if cfg.get("view_mode") == legacy_disabled else set(channels)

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
        panel.changed.connect(lambda p=panel: self._on_panel_changed(p))
        panel.close_requested.connect(lambda p=panel: self._remove_panel(p))
        panel.marker_requested.connect(self._add_marker_at)
        panel.plot.viewport().installEventFilter(self)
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
                panels = workspace["panels"]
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
        return {"type": kind, "version": 1, "workspaces": [
            {"name": ws["name"], "panels": [panel.to_dict() for panel in ws["panels"]]}
            for ws in self.workspaces
        ]}

    def _apply_template(self, kind, data):
        if not isinstance(data, dict) or data.get("type") != kind or data.get("version") != 1:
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
            workspaces = data.get("workspaces")
            if not isinstance(workspaces, list) or not 1 <= len(workspaces) <= 20:
                raise ValueError("Expected 1–20 workspaces")
            for ws in workspaces:
                if not isinstance(ws, dict) or not isinstance(ws.get("name"), str):
                    raise ValueError("Invalid workspace")
                if not isinstance(ws.get("panels"), list) or not 1 <= len(ws["panels"]) <= 32:
                    raise ValueError("Expected 1–32 panels in each workspace")
                for panel in ws["panels"]:
                    if not isinstance(panel, dict) or not isinstance(panel.get("channels"), list):
                        raise ValueError("Invalid panel")
                    if not all(type(i) is int and 0 <= i < MAX_CHANNELS for i in panel["channels"]):
                        raise ValueError("Invalid panel channel")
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

    def _reflow_workspace(self, ws: dict) -> None:
        panels = ws["panels"]
        maxp = ws.get("maximized")
        if maxp not in panels:
            maxp = None
            ws["maximized"] = None
        old = ws.get("splitter")
        if old is not None:
            for p in panels:
                p.setParent(None)
            ws["layout"].removeWidget(old)
            old.deleteLater()
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        ws["splitter"] = splitter
        ws["layout"].insertWidget(0, splitter, 1)

        if maxp is not None:
            for p in panels:
                p.setVisible(p is maxp)
                p.set_closable(len(panels) > 1)
                p.set_maximized(p is maxp)
            splitter.addWidget(maxp)
            maxp.show()
            ws["host"].setMinimumHeight(0)
            return

        for p in panels:
            p.setVisible(True)
            p.set_maximized(False)
        cols = 1 if len(panels) <= 1 else 2
        for start in range(0, len(panels), cols):
            row_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            row_split.setChildrenCollapsible(False)
            row_split.setHandleWidth(10)
            for panel in panels[start:start + cols]:
                row_split.addWidget(panel)
                panel.set_closable(len(panels) > 1)
                panel.show()
            splitter.addWidget(row_split)
            row_split.setSizes([1] * row_split.count())
        ws["host"].setMinimumHeight(0)

    def _bottom_resize_start(self, ws: dict) -> None:
        splitter = ws.get("splitter")
        if splitter is None:
            return
        sizes = list(splitter.sizes())
        if not sizes:
            return
        ws["_bottom_sizes"] = sizes
        ws["_bottom_last"] = sizes[-1]
        ws["_bottom_host"] = max(ws["host"].height(), sum(sizes))

    def _bottom_resize_move(self, ws: dict, delta: int) -> None:
        splitter = ws.get("splitter")
        sizes = ws.get("_bottom_sizes")
        last0 = ws.get("_bottom_last")
        host0 = ws.get("_bottom_host")
        if splitter is None or sizes is None or last0 is None or host0 is None:
            return
        delta = int(delta)
        if last0 + delta < 160:
            delta = 160 - last0
        if host0 + delta < 160:
            delta = 160 - host0
        target = list(sizes)
        target[-1] = last0 + delta
        ws["host"].setMinimumHeight(max(0, host0 + delta))
        ws["layout"].activate()
        splitter.setSizes(target)

    def _reset_all_window_sizes(self) -> None:
        for ws in self.workspaces:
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
        menu.exec(self.workspace_tabs.tabBar().mapToGlobal(pos))

    def _refresh_tab_buttons(self) -> None:
        bar = self.workspace_tabs.tabBar()
        for i in range(self.workspace_tabs.count()):
            btn = QtWidgets.QToolButton()
            btn.setText("×")
            btn.setObjectName("tabClose")
            btn.setToolTip(tr("关闭工作区"))
            btn.setFixedSize(17, 17)
            btn.setVisible(self.workspace_tabs.count() > 1)
            btn.clicked.connect(lambda _=False, idx=i: self._close_workspace(idx))
            bar.setTabButton(i, QtWidgets.QTabBar.ButtonPosition.RightSide, btn)

    def _switch_workspace(self, index: int) -> None:
        if index < 0 or index >= len(self.workspaces):
            return
        self.current_workspace = index
        self._refresh_markers()
        self._update_plots_from_buffer()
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
            self._schedule_save()

    def _add_panel(self) -> None:
        self._add_panel_after(None)

    def _add_panel_after(self, anchor: Optional[PlotPanel]) -> None:
        ws = self.workspaces[self.current_workspace]
        n = self.channel_count
        panel = self._create_panel({
            "title": tr("波形 {}", "Waveform {}").format(len(self.panels) + 1),
            "channels": list(range(min(4, n))),
            "auto_y": True,
            "follow": True,
        }, ws)
        if anchor in ws["panels"]:
            idx = ws["panels"].index(anchor) + 1
            ws["panels"].remove(panel)
            ws["panels"].insert(idx, panel)
        ws["maximized"] = None
        self._reflow_panels()
        self.panel_scroll.ensureWidgetVisible(panel)
        self._schedule_save()

    def _remove_panel(self, panel: PlotPanel) -> None:
        if len(self.panels) <= 1:
            return
        if panel in self.panels:
            self.panels.remove(panel)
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
            self.pause_btn.click()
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
            getattr(target or panels[0], action).click()

    def eventFilter(self, watched, event):
        if (event.type() == QtCore.QEvent.Type.MouseButtonPress
                and event.button() == QtCore.Qt.MouseButton.LeftButton):
            modifier = dict(MARKER_MODIFIERS).get(self.marker_modifier)
            if modifier is not None and event.modifiers() == modifier:
                for panel in self.panels:
                    if panel.plot.viewport() is watched:
                        view = panel.plot.getViewBox()
                        scene = panel.plot.mapToScene(event.position().toPoint())
                        if view.sceneBoundingRect().contains(scene):
                            self._add_marker_at(view.mapSceneToView(scene).x(), prompt=False)
                            return True
        return super().eventFilter(watched, event)

    def _show_help(self) -> None:
        HelpDialog(self).exec()

    def _show_settings(self) -> None:
        SettingsDialog(self).exec()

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

    def _add_marker_at(self, t: float, *, prompt=True) -> None:
        try:
            t = float(t)
        except (TypeError, ValueError):
            return
        if not math.isfinite(t):
            return
        default = tr("标记 {}", "Marker {}").format(len(self.markers) + 1)
        text = default
        if prompt:
            text, ok = QtWidgets.QInputDialog.getText(self, tr("添加标记"),
                tr("标记名称（可留空）", "Marker name (optional)"), QtWidgets.QLineEdit.EchoMode.Normal, default)
            if not ok:
                return
        self.markers.append({"t": t, "label": str(text).strip()[:40], "visible": True})
        self.markers.sort(key=lambda m: float(m.get("t", 0.0)))
        self._refresh_markers()
        self._refresh_marker_table()
        self._schedule_save()

    def _on_marker_visible(self, index: int, checked: bool) -> None:
        if 0 <= index < len(self.markers):
            self.markers[index]["visible"] = bool(checked)
            self._refresh_markers()
            self._schedule_save()

    def _on_marker_label(self, index: int, text: str) -> None:
        if 0 <= index < len(self.markers):
            label = str(text).strip()[:40]
            if self.markers[index].get("label", "") == label:
                return
            self.markers[index]["label"] = label
            self._refresh_markers()
            self._schedule_save()

    def _delete_marker(self, index: int) -> None:
        if 0 <= index < len(self.markers):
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

    def _on_snap_changed(self, *args) -> None:
        self.snap_enabled = bool(self.snap_cb.isChecked())
        self.snap_px = int(self.snap_spin.value())
        if hasattr(self, "snap_mode_combo"):
            self.snap_mode = str(self.snap_mode_combo.currentData() or "point")
        self.snap_spin.setEnabled(self.snap_enabled)
        for panel in self._all_panels():
            panel.set_snap(self.snap_enabled, self.snap_px, self.snap_near_point, self.snap_mode)
            panel.set_interaction_options(self.auto_unfollow_zoom, self.auto_unfollow_drag)
        self._schedule_save()

    def _build_channel_panel(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        w.setObjectName("rightPanel")
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(2, 2, 2, 2)
        v.setSpacing(4)

        g = QtWidgets.QGroupBox(tr("通道数据"))
        lay = QtWidgets.QVBoxLayout(g)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        head = QtWidgets.QHBoxLayout()
        self.channel_count_label = QtWidgets.QLabel(tr("通道数 {}", "{} channels").format(self.channel_count))
        self.channel_count_label.setStyleSheet("font-weight:600; color:#e6edf3;")
        self.reset_names_btn = QtWidgets.QPushButton(tr("重置名称"))
        self.reset_names_btn.setToolTip(tr("把所有通道名恢复为 通道1、通道2 ..."))
        self.reset_names_btn.clicked.connect(self._reset_names)
        head.addWidget(self.channel_count_label)
        head.addStretch(1)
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
        v.addWidget(g, 1)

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
        tabs.setObjectName("utilityTabs")

        raw = QtWidgets.QWidget()
        self.raw_page = raw
        rv = QtWidgets.QVBoxLayout(raw)
        rv.setContentsMargins(4, 4, 4, 4)
        rv.setSpacing(4)

        rbar = QtWidgets.QHBoxLayout()
        rbar.addWidget(QtWidgets.QLabel(tr("显示")))
        self.raw_mode = QtWidgets.QComboBox()
        self.raw_mode.addItem(tr("文本"), "ASCII")
        self.raw_mode.addItem(tr("十六进制"), "HEX")
        rbar.addWidget(self.raw_mode)

        self.raw_ts = QtWidgets.QCheckBox(tr("时间戳"))
        self.raw_ts.setToolTip(tr("显示每批数据的接收时间。", "Show the receive timestamp for each batch."))
        rbar.addWidget(self.raw_ts)

        self.raw_pause_btn = QtWidgets.QPushButton(tr("停止接收"))
        self.raw_pause_btn.setCheckable(True)
        self.raw_pause_btn.setToolTip(tr("保持串口连接，暂停保存新收到的数据。",
                                        "Keep the port open while discarding incoming samples."))
        self.raw_pause_btn.toggled.connect(self._on_raw_pause)
        self.raw_pause_btn.setEnabled(False)
        rbar.addWidget(self.raw_pause_btn)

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
        rv.addLayout(rbar)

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

        send = QtWidgets.QWidget()
        sv = QtWidgets.QVBoxLayout(send)
        sv.setContentsMargins(4, 4, 4, 4)
        sv.setSpacing(4)

        self.send_edit = QtWidgets.QPlainTextEdit()
        self.send_edit.setPlaceholderText(tr("输入要发送的内容…  Ctrl+回车 发送"))
        self.send_edit.setFixedHeight(38)

        sbar = QtWidgets.QHBoxLayout()
        sbar.addWidget(self.send_edit, 1)
        self.send_hex = QtWidgets.QCheckBox(tr("十六进制"))
        sbar.addWidget(self.send_hex)
        self.send_escapes = QtWidgets.QCheckBox(tr("转义", "Escapes"))
        self.send_hex.toggled.connect(self.send_escapes.setDisabled)
        sbar.addWidget(self.send_escapes)
        sbar.addWidget(QtWidgets.QLabel(tr("行尾")))
        self.send_eol = QtWidgets.QComboBox()
        for ending in LINE_ENDINGS:
            self.send_eol.addItem(ending or tr("无"), ending)
        sbar.addWidget(self.send_eol)
        self.send_btn = QtWidgets.QPushButton(tr("发送"))
        self.send_btn.setObjectName("primary")
        self.send_btn.clicked.connect(self._send_data)
        sbar.addWidget(self.send_btn)
        sv.addLayout(sbar)

        shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Return"), self.send_edit)
        shortcut.activated.connect(self._send_data)
        rv.addWidget(send)
        self.send_tab = tabs.addTab(self._scroll_bottom_page(raw), tr("串口终端", "Serial terminal"))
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
        self.ai_copy_request = QtWidgets.QPushButton(tr("复制请求命令"))
        self.ai_copy_request.setEnabled(False)
        self.ai_copy_request.clicked.connect(self._copy_ai_request)
        self.ai_copy_raw = QtWidgets.QPushButton(tr("复制原始数据请求", "Copy raw request"))
        self.ai_copy_raw.setEnabled(False)
        self.ai_copy_raw.clicked.connect(lambda: self._copy_ai_request(raw=True))
        self.ai_status = QtWidgets.QLabel(tr("本地接口已停止"))
        self.ai_status.setWordWrap(True)
        for control in (self.ai_toggle, self.ai_copy_request, self.ai_copy_raw, self.ai_status):
            tools.addWidget(control)
        tools.addStretch()
        layout.addLayout(tools)

        send_tools = QtWidgets.QVBoxLayout()
        self.ai_allow_send = QtWidgets.QCheckBox(tr("允许 AI 发送已保存的命令", "Allow AI to send saved presets"))
        self.ai_allow_send.setToolTip(tr("授权仅适用于当前串口连接，修改预设或断开连接后失效。",
                                         "Applies to this connection only. Editing presets or disconnecting revokes it."))
        self.ai_allow_send.setEnabled(False)
        self.ai_allow_send.toggled.connect(self._allow_ai_sends)
        self.ai_copy_send = QtWidgets.QPushButton(tr("复制发送示例", "Copy send example"))
        self.ai_copy_send.setEnabled(False)
        self.ai_copy_send.clicked.connect(self._copy_ai_send)
        send_tools.addWidget(self.ai_allow_send)
        send_tools.addWidget(self.ai_copy_send)
        send_tools.addStretch()
        layout.addLayout(send_tools)
        control_row = QtWidgets.QVBoxLayout()
        self.ai_control = QtWidgets.QCheckBox(tr("允许 AI 接管配置", "Allow AI configuration control"))
        self.ai_control.setEnabled(False)
        self.ai_control.toggled.connect(self._set_ai_control)
        control_row.addWidget(self.ai_control)
        copy_tools = QtWidgets.QPushButton(tr("复制工具接口请求", "Copy tools request"))
        copy_tools.clicked.connect(self._copy_ai_tools)
        control_row.addWidget(copy_tools)
        control_row.addStretch()
        layout.addLayout(control_row)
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
            self.ai_copy_request.setEnabled(False)
            self.ai_copy_raw.setEnabled(False)
            self.ai_allow_send.setEnabled(False)
            self.ai_control.setChecked(False)
            self.ai_control.setEnabled(False)
            return
        try:
            self.read_api = SampleReadServer(self.buffer.snapshot_range, self.channel_names[:self.channel_count])
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, tr("接口启动失败"), str(exc))
            return
        self.ai_status.setText(self.read_api.url)
        self.read_api.raw_segments = tuple(self.raw_segments)
        self.ai_toggle.setText(tr("停止本地接口"))
        self.ai_copy_request.setEnabled(True)
        self.ai_copy_raw.setEnabled(True)
        self.ai_control.setEnabled(True)
        self.ai_allow_send.setEnabled(isinstance(self.worker, SerialWorker))

    def _revoke_ai_commands(self):
        if self.read_api is not None:
            self.read_api.revoke_commands()
        with QtCore.QSignalBlocker(self.ai_allow_send):
            self.ai_allow_send.setChecked(False)
        self.ai_copy_send.setEnabled(False)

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
        self.ai_copy_send.setEnabled(True)

    def _copy_ai_send(self):
        api = self.read_api
        grant = api.command_grant if api is not None else None
        if grant is None:
            return
        group, name = next(iter(grant.presets))
        body = json.dumps({"group": group, "name": name}, ensure_ascii=True).replace("'", "''")
        url = api.url.replace("/samples", "/send")
        command = (f"""'{body}' | curl.exe --noproxy 127.0.0.1 -H "Authorization: Bearer {api.token}" """
                   f"""-H "X-Reader: AI" -H "Content-Type: application/json" --data-binary '@-' "{url}" """).rstrip()
        QtWidgets.QApplication.clipboard().setText(command)

    def _copy_ai_request(self, raw=False):
        api = self.read_api
        if api is not None:
            url = api.url.replace("/samples", "/raw?limit=4096") if raw else api.url + "?limit=200"
            command = f'curl.exe --noproxy 127.0.0.1 -H "Authorization: Bearer {api.token}" -H "X-Reader: AI" "{url}"'
            QtWidgets.QApplication.clipboard().setText(command)

    def _copy_ai_tools(self):
        if self.read_api is not None:
            url = self.read_api.url.replace("/samples", "/tools")
            QtWidgets.QApplication.clipboard().setText(
                f'curl.exe --noproxy 127.0.0.1 -H "Authorization: Bearer {self.read_api.token}" "{url}"')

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
        if tool == "get_state":
            return {**state(), "channels": self._template_payload("channels"),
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
            if theme not in ("studio", "classic") or type(window) not in (int, float) or not 1 <= window <= 60 or not isinstance(sync, bool):
                raise ValueError("Invalid display options")
            self.theme = theme
            self.window_spin.setValue(window)
            self.sync_action.setChecked(sync)
            self._apply_style()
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
        self.ai_allow_send.setEnabled(enabled)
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
            self.ai_list.clear()
            for event in self.ai_events:
                rows = event.payload.get("rows", [])
                at = time.strftime("%H:%M:%S", time.localtime(event.received_at))
                span = f" · {rows[0][0]:.3f}–{rows[-1][0]:.3f} s" if rows else ""
                if "control" in event.payload:
                    action = event.payload["control"]
                    amount = f'{action["tool"]} · {action["status"]}'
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
        if "control" in payload:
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
    def _apply_style(self) -> None:
        studio = self.theme == "studio"
        skin_dir = os.path.join(getattr(sys, "_MEIPASS", _HERE), "themes")
        with open(os.path.join(skin_dir, self.theme + ".qss"), encoding="utf-8") as sheet:
            stylesheet = re.sub(r"([\d.]+)pt", lambda m: f"{float(m[1]) * self.ui_zoom / 100:g}pt", sheet.read())
            self.setStyleSheet(stylesheet)
        for panel in self._all_panels():
            panel.apply_theme(studio)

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

    def _update_port_state(self) -> None:
        self._refresh_connection_lamp(time.perf_counter())
        connected = self.worker is not None
        self.refresh_btn.setEnabled(not connected)
        self.port_combo.setEnabled(not connected)
        self.baud_combo.setEnabled(not connected)
        self.protocol_combo.setEnabled(not connected)
        self.sample_rate_spin.setEnabled(not connected)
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
        idx = self.raw_mode.findData(raw_mode)
        if idx >= 0:
            self.raw_mode.setCurrentIndex(idx)

        try:
            self.worker = SerialWorker(
                self.buffer, port, baud, proto,
                bytesize=bytesize, parity=parity, stopbits=stopbits,
                xonxoff=xonxoff, rtscts=rtscts, dsrdtr=dsrdtr,
                time_offset=time_offset, sample_rate=self.sample_rate_spin.value(),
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
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        yes = box.addButton(ok_text, QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("取消"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def _start_demo(self) -> None:
        self._stop_source()
        self._rebuild_channels(max(18, self.buffer.channels))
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
        source.error.connect(self._on_source_error)
        source.send_error.connect(self._on_send_error)
        source.finished.connect(self._on_source_finished)
        source.channels_changed.connect(self._on_channels_changed)

    def _stop_source(self) -> None:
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
        self.fps_label.setText(tr("0 帧/秒"))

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
            self.fps_label.setText(tr("0 帧/秒"))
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

    def _choose_channel_color(self, index):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(tr("选择通道颜色", "Choose channel color"))
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel(tr("预设颜色", "Color presets")))
        grid = QtWidgets.QGridLayout()
        field = QtWidgets.QLineEdit(self.channel_palette[index])
        preview = QtWidgets.QLabel()
        preview.setFixedSize(30, 22)
        for n, preset in enumerate(COLORS):
            button = QtWidgets.QToolButton()
            button.setFixedSize(28, 24)
            button.setStyleSheet(f"background-color: {preset}")
            button.setToolTip(preset)
            button.setAccessibleName(preset)
            button.clicked.connect(lambda _, value=preset: field.setText(value))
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

        def update_preview(value):
            valid = re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None
            apply_color.setEnabled(valid)
            preview.setStyleSheet(f"background-color: {value}" if valid else "")

        field.textChanged.connect(update_preview)
        update_preview(field.text())
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        color = QtGui.QColor(field.text())
        if color.isValid():
            self.channel_palette[index] = color.name()
            self._rebuild_channels(self.channel_count)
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
        self._reset_data()
        self._remove_history_file()

    def _reset_data(self) -> None:
        self.plot_snapshots.clear()
        self._clear_raw_memory()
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

    def _update_raw_view(self) -> None:
        if not self.raw_segments and not self.terminal_tx:
            return
        mode = self.raw_mode.currentData()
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
        for ts, direction, chunk in reversed(selected):
            prefix = f"[{direction}] "
            if timestamps:
                prefix = time.strftime("[%H:%M:%S]", time.localtime(ts)) + " " + prefix
            if mode == "HEX":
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
                text, self.send_hex.isChecked(), self.send_eol.currentData(), self.send_escapes.isChecked()
            )
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, tr("发送内容"), str(exc))
            return

        self._queue_send(data)

    def _load_command(self, item):
        self.send_edit.setPlainText(item["text"])
        self.send_hex.setChecked(item["hex"])
        self.send_escapes.setChecked(item.get("escapes", False))
        self.send_eol.setCurrentIndex(self.send_eol.findData(item["ending"]))
        self.bottom_tabs.setCurrentIndex(self.send_tab)
        self.bottom_tabs.show()

    def _queue_send(self, data):
        if not data:
            return
        w = self.worker
        if not isinstance(w, SerialWorker):
            QtWidgets.QMessageBox.information(self, tr("串口不可用"), tr("请先连接真实串口后再发送。"))
            return
        if not w.send(data):
            self.statusBar().showMessage(tr("发送请求未入队，串口尚未打开或发送队列已满"), 6000)

    def _update_csv_button(self) -> None:
        job = self.csv_job
        if job is not None:
            recording = job.snapshot is None and not job.stopping.is_set()
            self.record_btn.setText(tr("结束录制并导出") if recording else tr("正在导出 CSV…"))
            self.record_btn.setEnabled(recording)
        else:
            self.record_btn.setText(tr("开始录制 CSV"))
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
        path = self._csv_path(tr("选择录制结束后保存的 CSV 文件"))
        if path and w is self.worker and self.csv_job is None:
            job = CsvExport(path, tuple(self.channel_names))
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
        ts, data = self.buffer.snapshot_range(t0, t1)
        if ts is None:
            self.statusBar().showMessage(tr("选区内没有历史数据"), 4000)
            return
        self.csv_job = CsvExport(path, tuple(self.channel_names[:data.shape[0]]), (ts, data))
        self.csv_job.start()
        self._update_csv_button()

    def _poll_csv(self) -> None:
        job = self.csv_job
        if job is None or job.is_alive():
            return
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
        if self.plot_paused:
            return
        last_ts, last_values = self.buffer.latest()
        if last_ts is None:
            return
        oldest_ts = self.buffer.oldest_ts()
        if oldest_ts is None:
            for panel in self.panels:
                panel.time_slider.sync((0.0, 0.0), (0.0, 0.0))
            return
        window = float(self.window_spin.value())
        history = float(self.history_spin.value())
        snapshots = {}
        channels = tuple(sorted({i for panel in self.panels if panel.isVisible()
                                 for i in panel.line_channels if i < len(last_values) and self.channel_visible[i]}))
        rows = {channel: i for i, channel in enumerate(channels)}
        for panel in self.panels:
            if not panel.isVisible():
                continue
            panel._update_bar_controls(self.channel_visible)
            bounds = (last_ts - history, last_ts)
            if panel.follow.isChecked():
                t1 = last_ts
                span = panel.follow_width or min(window, history)
                t0 = t1 - span
                panel.plot.setXRange(t0, t1, padding=0)
            else:
                x0, x1 = panel.plot.viewRange()[0]
                panel.time_slider.sync(bounds, (x0, x1), oldest_ts)
                t1 = min(float(x1), last_ts)
                t0 = float(x0)
                if t1 < t0:
                    panel.clear_data(reset_slider=False)
                    continue
            viewport = panel.plot.viewport()
            pixels = round(viewport.width() * viewport.devicePixelRatioF())
            plotted_channels = sum(i in rows for i in panel.line_channels)
            point_budget = max(240, 12000 // max(1, plotted_channels))
            max_points = max(240, min(point_budget, 128 * max(1, pixels * 3 // 128)))
            t0 = max(t0, oldest_ts)
            key = (t0, t1, max_points, channels)
            if key not in snapshots:
                if key in self.plot_snapshots:
                    snapshots[key] = self.plot_snapshots[key]
                else:
                    if channels:
                        ts, data = self.buffer.snapshot_range(t0, t1, channels=channels)
                        snapshots[key] = peak_samples(ts, data, max_points) if ts is not None else None
                    else:
                        snapshots[key] = None
            snapshot = snapshots[key]
            panel.sample_lookup = (
                lambda x, start=t0, end=t1: self.buffer.nearest_sample(x, start, end)
            ) if panel.snap_enabled and panel.snap_mode == "all" else None
            if snapshot is not None:
                panel.update_data(*snapshot, self.channel_visible, latest_ts=last_ts, channel_rows=rows)
            if panel.bar_channels:
                sample = self.buffer.nearest_sample(t1, t0, t1) if t1 != last_ts else (last_ts, last_values)
                values = sample[1] if sample is not None else None
                if values is not None:
                    panel.update_bars(values, self.channel_visible, tuple(panel.plot.viewRange()[0]))
                elif snapshot is None and (panel._display_ts is not None or panel._bar_render_key is not None):
                    panel.clear_data(reset_slider=False)
            elif snapshot is None and panel._display_ts is not None:
                panel.clear_data(reset_slider=False)
            panel.update_auto_y()
            panel.time_slider.sync(bounds, tuple(panel.plot.viewRange()[0]), oldest_ts)
        self.plot_snapshots = snapshots
        if last_values is not None:
            for i, row in enumerate(self.rows):
                row.set_value(float(last_values[i]) if i < last_values.size else float("nan"))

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

    def _collect_terminal_tx(self, worker):
        if isinstance(worker, SerialWorker):
            with worker.raw_lock:
                self.terminal_tx.extend(worker.tx_log)
                worker.tx_log.clear()

    def _tick_impl(self) -> None:
        now = time.perf_counter()
        self._refresh_connection_lamp(now)
        self._poll_ai()
        w = self.worker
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
                self.fps_label.setText(tr("{:.0f} 帧/秒", "{:.0f} frames/s").format(self.fps))
                self.rx_label.setText(tr("接收 {}", "RX {}").format(fmt_bytes(w.rx_bytes)))
                self.tx_label.setText(tr("发送 {}", "TX {}").format(fmt_bytes(w.tx_bytes)))
                self.frame_label.setText(tr("帧 {}", "Frames {}").format(w.frames))
                resync = int(getattr(getattr(w, "parser", None), "resyncs", 0))
                self.drop_label.setText(tr("重同步 {}", "Resync {}").format(resync))
                self._update_baud_budget()

            if now - self._last_raw_update >= 0.2:
                self._last_raw_update = now
                if getattr(self, "raw_page", None) is not None and self.raw_page.isVisible():
                    self._update_raw_view()
        if now >= self._next_checkpoint:
            self._next_checkpoint = now + 15.0
            self._checkpoint_history()
        if now >= self._next_draw:
            started = time.perf_counter()
            self._update_plots_from_buffer()
            finished = time.perf_counter()
            # Leave a turn for the event loop after expensive view updates.
            self._next_draw = finished + min(0.12, (finished - started) * 0.75)

    # ------------------------------------------------------------- config
    def _load_history_file(self) -> None:
        if not self.save_history_enabled:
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
                self.buffer.load(ts, data)
                self._history_loaded = True
                return
            except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
                continue

    def _checkpoint_history(self):
        if not self.save_history_enabled or self._skip_history_on_close:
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
        if not self.save_history_enabled or self._skip_history_on_close:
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
            "marker_modifier": self.marker_modifier,
            "theme": self.theme,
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
                {"name": ws["name"], "panels": [p.to_dict() for p in ws["panels"]]}
                for ws in self.workspaces
            ],
            "current_workspace": int(self.current_workspace),
            "window_s": float(self.window_spin.value()),
            "history_s": float(self.history_spin.value()),
            "protocol": self.protocol_combo.currentData(),
            "baud": self.baud_combo.currentText(),
            **self._serial_format(),
            "sample_rate": self.sample_rate_spin.value(),
            "raw_mode": self.raw_mode.currentData(),
            "raw_ts": bool(self.raw_ts.isChecked()),
            "markers": self.markers,
            "show_markers": bool(self.show_markers),
            "show_marker_labels": bool(self.show_marker_labels),
            "snap_enabled": bool(self.snap_enabled),
            "snap_px": int(self.snap_px),
            "snap_near_point": bool(self.snap_near_point),
            "snap_mode": self.snap_mode,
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
            write_settings(self.config_path, self._settings_snapshot())
            self._config_source_version = SCHEMA_VERSION
        except Exception as exc:
            self.statusBar().showMessage(tr("保存配置失败。{}", "Could not save settings. {}").format(exc), 3000)
            return False
        return True

    def _begin_close(self, updating=False) -> bool:
        if self._closing:
            return True
        self._closing = True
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

    def _run_update_task(self, operation, callback, status):
        self.update_btn.setEnabled(False)
        self.statusBar().showMessage(status)
        task = UpdateTask(operation, self)
        self.update_task = task

        def completed(result, error):
            task.wait()
            self.update_task = None
            task.deleteLater()
            self.update_btn.setEnabled(True)
            self.statusBar().clearMessage()
            if error is not None:
                QtWidgets.QMessageBox.warning(self, tr("更新失败", "Update failed"), error)
            else:
                callback(result)

        task.completed.connect(completed)
        task.start()

    def _check_update(self):
        self._run_update_task(latest_release, self._offer_download, tr("正在检查更新…", "Checking for updates…"))

    def _offer_download(self, release):
        title = tr("检查更新", "Check for updates")
        if release is None:
            QtWidgets.QMessageBox.information(self, title, tr("暂无更新版本。", "No newer release found."))
            return
        answer = QtWidgets.QMessageBox.question(
            self, title,
            tr("发现版本 {}。现在下载并校验？", "Version {} is available. Download and verify it now?").format(release.version)
        )
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self._prepare_update(release=release)

    def _local_update(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("选择更新包", "Select update archive"), "", "INFINILOG (*.zip)"
        )
        if path:
            self._prepare_update(archive=path)

    def _prepare_update(self, **source):
        self._run_update_task(
            lambda: stage_update(Path(_HERE), **source), self._install_update,
            tr("正在准备并校验更新包…", "Preparing and verifying the update…"),
        )

    def _install_update(self, update):
        stage, version = update
        title = tr("安装更新", "Install update")
        answer = QtWidgets.QMessageBox.question(
            self, title,
            tr("安装 {} 并重启？当前配置和波形历史会先保存。",
               "Install {} and restart? Settings and waveform history will be saved first.").format(version),
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            shutil.rmtree(stage, ignore_errors=True)
            return
        try:
            if not self._begin_close(updating=True):
                raise OSError(tr("保存配置或历史失败，已停止安装。", "Settings or history could not be saved. Update cancelled."))
            launch_installer(Path(_HERE), stage, self.config_path)
        except OSError as exc:
            self._closing = False
            self.timer.start()
            shutil.rmtree(stage, ignore_errors=True)
            QtWidgets.QMessageBox.warning(self, title, str(exc))
            return
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.update_task is not None:
            self.statusBar().showMessage(tr("更新检查或校验正在进行。", "Update check or verification is in progress."))
            event.ignore()
            return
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
        from dm_can_native import run_helper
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
    app.setStyle("Fusion")
    app.setFont(QtGui.QFont("Microsoft YaHei UI", 9))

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
        fault_stream.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] INFINILOG {VERSION} session\n")
        fault_stream.flush()
        faulthandler.enable(fault_stream, all_threads=True)
    except OSError:
        fault_stream = None

    win = MainWindow(config_path=args.config)
    if args.demo:
        # 命令行演示不覆盖用户的持久化历史（不修改用户的设置）
        win._skip_history_on_close = True
    app.aboutToQuit.connect(win._begin_close)
    win.show()
    win._install_shortcuts()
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
        while result == 23 and getattr(win, "_pending_settings_restart", False):
            config_path = win.config_path
            win._begin_close()
            app.aboutToQuit.disconnect(win._begin_close)
            win.close()
            win = MainWindow(config_path=config_path)
            app.aboutToQuit.connect(win._begin_close)
            win.show()
            win._install_shortcuts()
            result = app.exec()
        return result
    finally:
        if fault_stream is not None:
            faulthandler.disable()
            fault_stream.close()


if __name__ == "__main__":
    raise SystemExit(main())
