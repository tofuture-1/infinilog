"""Protocol decoding, sample ring and input workers."""
from __future__ import annotations

from collections import deque
import math
import queue
import re
import threading
import time
from typing import Optional

import numpy as np
import serial
from PySide6 import QtCore
from app.ui.localization import tr
from app.core.recording import CsvExport
from app.core import native_capture

JF_TAIL = b"\x00\x00\x80\x7f"
MAX_CHANNELS = 32
CAPACITY = 600000
RAW_DISPLAY_BYTES = 4096


class ParserBase:
    name = "Base"

    def __init__(self, max_channels: int = MAX_CHANNELS):
        self.max_channels = max_channels
        self.buf = bytearray()
        self.frames = 0
        self.native_batches = 0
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

        if native_capture.LIB and len(self.buf) >= 8 and self.max_channels > 0:
            batch = native_capture.justfloat(bytes(self.buf), self.max_channels)
            if batch is not None:
                used, invalid, frames = batch
                del self.buf[:used]
                self.resyncs += invalid
                self.native_batches += 1
                return self._accept(frames)
        return self._accept(self._python_frames())

    def _python_frames(self):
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
            yield arr
        if pos:
            del self.buf[:pos]

    def _accept(self, frames):
        out = []
        for arr in frames:
            n = arr.size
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

        return out


class FireWaterParser(ParserBase):
    name = "FireWater"
    precise_clock = False

    def feed(self, data: bytes) -> list[np.ndarray]:
        self.buf.extend(data)
        if len(self.buf) > 2_000_000:
            del self.buf[:-1_000_000]

        if not self.precise_clock and native_capture.LIB and self.max_channels > 0:
            end = self.buf.rfind(b"\n") + 1
            if not end:
                return []
            # The FFI cost dominates short reads. Never wait for a larger batch.
            result = (native_capture.firewater(bytes(self.buf[:end]), self.max_channels)
                      if self.buf.count(b"\n") >= 5 else None)
            if result is not None:
                del self.buf[:end]
                self.frames += len(result)
                self.channels = max(self.channels, max(map(len, result), default=0))
                self.native_batches += 1
                return result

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
            out.append(np.asarray(values, dtype=np.float64 if self.precise_clock else np.float32))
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

    def nearby_timestamps(self, x, count=512):
        """Bounded chronological copy around x, including a possible ring wrap."""
        with self.lock:
            n = min(self.count, count)
            if not n:
                return np.empty(0)
            first = (self.next_index - self.count) % self.capacity
            split = min(self.count, self.capacity - first)
            index = int(self.ts[first:first + split].searchsorted(x))
            if index == split:
                index += int(self.ts[:self.count - split].searchsorted(x))
            offset = max(0, min(index - n // 2, self.count - n))
            lo = (first + offset) % self.capacity
            if lo + n <= self.capacity:
                return self.ts[lo:lo + n].copy()
            return np.concatenate((self.ts[lo:], self.ts[:lo + n - self.capacity]))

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


class BaseSource(QtCore.QThread):
    error = QtCore.Signal(str)
    send_error = QtCore.Signal(str)
    closed = QtCore.Signal()
    channels_changed = QtCore.Signal(int)

    def __init__(self, buffer: ChannelBuffer):
        super().__init__()
        self.buffer = buffer
        self.stream = None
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
        if self.stream is not None:
            self.stream.publish(((t, frame.copy()),))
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
        clock_channel: int = 0,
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
        self.clock_channel = clock_channel if isinstance(self.parser, FireWaterParser) and 1 <= clock_channel <= MAX_CHANNELS else 0
        if self.clock_channel:
            self.parser.precise_clock = True
        self._device_ms = None
        self.clock_pair = None
        self.sample_rate = 0 if self.clock_channel else sample_rate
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
        if self.clock_channel:
            # Preserve board intervals even if the USB bridge delivers many lines at once.
            previous = self._last_frame_t
            index = self.clock_channel - 1
            for i, frame in enumerate(frames):
                tick = float(frame[index]) if index < len(frame) else math.nan
                valid = math.isfinite(tick) and 0 <= tick < 2**32
                if previous is not None:
                    delta = tick - self._device_ms if valid and self._device_ms is not None else 0
                    if delta < -(2**31):
                        delta += 2**32
                    times[i] = previous + delta / 1000 if 0 < delta <= 3600000 else max(times[i], previous + 1e-6)
                self._device_ms = tick if valid else None
                previous = times[i]
        if self.sample_rate or self._device_ms is not None:
            # Publish both times together so the UI does not pair different reads.
            self.clock_pair = (arrival, float(times[-1]))
        old_channels = self.buffer.channels
        self.frame_channels = int(frames[-1].size)
        if len(frames) > 1 and all(frame.size == self.frame_channels for frame in frames):
            block = np.stack(frames)
            self.buffer.append_batch(block, times)
            recorder = self.recorder
            if recorder is not None:
                recorder.append_batch(tuple(zip(times, frames)))
            if self.stream is not None:
                block.flags.writeable = False
                self.stream.publish(tuple(zip(times, block)))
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
