"""Asynchronous CSV storage and interrupted recording recovery."""
import csv
import math
import os
from pathlib import Path
import queue
import shutil
import tempfile
import threading
import time
from PySide6.QtCore import QLockFile
from app.ui.localization import tr


def recover_recordings(index):
    """Publish complete rows only. Keep the source part intact on any failure."""
    recovered = []
    for marker in Path(index).glob("*.pending"):
        lock = QLockFile(str(marker) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            continue
        try:
            part = Path(marker.read_text(encoding="utf8"))
            if not part.name.startswith("infinilog-") or not part.name.endswith(".csv.part"):
                continue
            target = part.with_suffix(".recovered.csv")
            if not part.exists() or target.exists():
                continue
            with part.open("rb") as source:
                header = source.readline()
                if not header.startswith(b"\xef\xbb\xbftime_s,") or not header.endswith(b"\n"):
                    continue
                source.seek(0, 2)
                end = source.tell()
                source.seek(max(0, end - 65536))
                tail = source.read()
                last = tail.rfind(b"\n")
                if last < 0 or end - len(tail) + last + 1 <= len(header):
                    continue
                size = end - len(tail) + last + 1
                source.seek(0)
                with tempfile.NamedTemporaryFile(dir=part.parent, delete=False) as output:
                    tmp = Path(output.name)
                    try:
                        while size:
                            block = source.read(min(size, 1048576))
                            if not block:
                                raise IOError("Truncated recording")
                            output.write(block)
                            size -= len(block)
                        output.flush()
                        os.fsync(output.fileno())
                    except Exception:
                        output.close()
                        tmp.unlink(missing_ok=True)
                        raise
            try:
                if os.name == "nt":
                    os.rename(tmp, target)
                else:
                    os.link(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
            recovered.append(target)
            marker.unlink()
        except (OSError, ValueError):
            continue
        finally:
            lock.unlock()
    return recovered


class CsvExport(threading.Thread):
    """连续录制和历史选区共用后台写盘与文件收尾逻辑。"""

    def __init__(self, path, names, snapshot=None, *, recovery_dir=None, compact=False):
        super().__init__()
        self.recovery_dir = recovery_dir
        self.path = path
        self.names = names
        self.compact = compact
        self.width = 0 if compact else len(names)
        self.initial_width = self.width
        self.snapshot = snapshot
        self.pending = queue.Queue(maxsize=8192)
        self._pending_rows = 0
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.error = ""
        self.disk_warning = ""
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

    @property
    def warning(self):
        if self.disk_warning:
            return self.disk_warning
        if self._pending_rows >= 32768 or self.pending.qsize() >= 4096:
            return tr("CSV 写入积压超过一半，请检查磁盘速度", "CSV backlog above 50%. Check disk speed.")
        return ""

    def _check_space(self, folder):
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        self.disk_warning = (tr("CSV 目标盘剩余不足 512 MiB，请尽快结束录制",
                                "Less than 512 MiB free. Finish recording soon.")
                             if free < 512 * 1024 ** 2 else "")

    def finish(self):
        with self.lock:
            self.stopping.set()

    def run(self):
        marker = lock = None
        try:
            folder = os.path.dirname(os.path.abspath(self.path))
            self._check_space(folder)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8-sig", newline="", dir=folder,
                prefix="infinilog-", suffix=".csv.part", delete=False,
            ) as file:
                self.partial_path = file.name
                if self.recovery_dir:
                    marker = Path(self.recovery_dir) / (Path(file.name).name + ".pending")
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    lock = QLockFile(str(marker) + ".lock")
                    lock.setStaleLockTime(0)
                    if not lock.tryLock(0):
                        raise OSError("Recording already active")
                    marker.write_text(file.name, encoding="utf8")
                writer = csv.writer(file)
                if not self.compact:
                    writer.writerow(["time_s", *self.names])
                synced_at = time.monotonic()

                def sync_partial(force=False):
                    nonlocal synced_at
                    now = time.monotonic()
                    if force or now - synced_at >= 2:
                        file.flush()
                        os.fsync(file.fileno())
                        synced_at = now
                        if not force:
                            self._check_space(folder)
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
                if self.compact and not self.rows:
                    writer.writerow(["time_s", *self.names])
                sync_partial(force=True)
            if not self.error:
                if self.width > self.initial_width:
                    self._widen()
                else:
                    os.replace(self.partial_path, self.path)
                self.partial_path = ""
        except Exception as exc:
            self.error = str(exc)
            self.finish()
        finally:
            if lock and lock.isLocked():
                try:
                    if not self.partial_path:
                        marker.unlink(missing_ok=True)
                finally:
                    lock.unlock()

    def _widen(self):
        # Only variable-width streams need a second pass. Preserve the
        # recoverable original until the replacement has succeeded.
        with tempfile.NamedTemporaryFile(dir=Path(self.path).parent, mode="w",
                                         encoding="utf-8-sig", newline="", delete=False) as dest:
            tmp = Path(dest.name)
        try:
            with open(self.partial_path, encoding="utf-8-sig", newline="") as src, tmp.open(
                    "w", encoding="utf-8-sig", newline="") as dest:
                reader = csv.reader(src)
                next(reader)
                writer = csv.writer(dest)
                writer.writerow(["time_s", *self.names[:self.width]])
                for row in reader:
                    writer.writerow(row + [""] * (1 + self.width - len(row)))
                dest.flush()
                os.fsync(dest.fileno())
            os.replace(tmp, self.path)
            Path(self.partial_path).unlink()
        finally:
            tmp.unlink(missing_ok=True)

    def _write_row(self, writer, t, frame):
        if self.compact:
            self.width = max(self.width, len(frame))
            if not self.rows:
                self.initial_width = self.width
                writer.writerow(["time_s", *self.names[:self.width]])
        values = [str(value) if math.isfinite(value) else "" for value in frame]
        writer.writerow([t, *values, *([""] * (self.width - len(values)))])
        self.rows += 1
