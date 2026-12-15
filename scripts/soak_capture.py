"""Exercise the real serial worker, plots, history checkpoints and CSV recorder."""
import argparse
import csv
import ctypes
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infinilog import CsvExport, JF_TAIL, MainWindow, QtCore, QtWidgets, SerialWorker, np


RATE = 1000
CHANNELS = 8


class VirtualSerial:
    def __init__(self, total):
        self.total = total
        self.sent = 0
        self.is_open = True
        self.started = time.monotonic()
        self.last_read = self.started
        self.suspended_seconds = 0.0
        record = np.dtype([("values", "<f4", (CHANNELS,)), ("tail", "V4")])
        self.records = np.empty(64, dtype=record)
        self.records["tail"] = np.void(JF_TAIL)

    @property
    def in_waiting(self):
        return self.records.nbytes

    def read(self, _size):
        while self.is_open:
            now = time.monotonic()
            pause = now - self.last_read
            self.last_read = now
            if pause > 1.0:
                # A real periodic source does not emit a sleep interval's entire
                # backlog in one burst. Preserve the sequence and extend the run.
                self.started += pause
                self.suspended_seconds += pause
            due = min(self.total, int((now - self.started) * RATE))
            count = min(64, due - self.sent)
            if count > 0:
                batch = self.records[:count]
                sequence = np.arange(self.sent, self.sent + count)
                batch["values"][:, 0] = sequence
                for channel in range(1, CHANNELS):
                    batch["values"][:, channel] = (sequence * channel % 1021) - 510
                self.sent += count
                return batch.tobytes()
            time.sleep(0.002)
        return b""

    def close(self):
        self.is_open = False


def verify(path, total):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        header = next(rows)
        if len(header) != CHANNELS + 1 or header[0] != "time_s":
            raise ValueError(f"Unexpected CSV header: {header}")
        previous = -1.
        count = 0
        for index, row in enumerate(rows):
            timestamp = float(row[0])
            expected = [index] + [(index * channel % 1021) - 510 for channel in range(1, CHANNELS)]
            if not timestamp > previous or list(map(float, row[1:])) != expected:
                raise ValueError(f"CSV differs at frame {index}: {row}")
            previous = timestamp
            count += 1
        if count != total:
            raise ValueError(f"Expected {total} frames; verified {count}")
    return count


def run(seconds, directory, mixed=False):
    directory.mkdir(parents=True, exist_ok=False)
    progress = directory / "progress.json"
    total = seconds * RATE
    preferences = directory / "settings.json"
    panels = [{"title": f"Scope {i + 1}", "channels": list(range(CHANNELS)), "follow": True}
              for i in range(4)]
    if mixed:
        panels.extend({"type": kind, "bindings": list(range(n))}
                      for kind,n in (("imu",4),("accel",3),("value",1),("slider",1)))
    preferences.write_text(json.dumps({"version": 2, "channel_count": CHANNELS, "save_history": True,
                                       "workspaces": [{"name": "Soak", "panels": panels}]}), encoding="utf-8")
    app = QtWidgets.QApplication([])
    window = MainWindow(str(preferences))
    window.history_path = str(directory / "history.npz")
    window.show()
    csv_path = directory / "recording.csv"
    recorder = CsvExport(str(csv_path), tuple(window.channel_names[:CHANNELS]))
    worker = SerialWorker(window.buffer, "virtual-soak", 921600, "JustFloat", sample_rate=RATE)
    worker.recorder = recorder
    window.worker = worker
    window.csv_job = recorder
    window._wire_source(worker)
    worker_errors = []
    worker.error.connect(worker_errors.append)
    clock = time.monotonic
    started = clock()
    last_tick = started
    last_progress = started - 60
    delays = {"max_ms": 0., "over_100_ms": 0, "over_500_ms": 0, "over_1000_ms": 0}
    sequence_index = None

    gaps = []
    paints = []
    peak_queue = 0
    main_id = threading.get_ident()
    finished = threading.Event()

    def watch_ui():
        sampled = None
        while not finished.wait(.1):
            tick = last_tick
            if tick != sampled and clock()-tick >= .45:
                sampled = tick
                frame = sys._current_frames().get(main_id)
                if frame is not None:
                    with (directory/"ui-stacks.log").open("a", encoding="utf-8") as stream:
                        print(f"t={clock()-started:.3f}s frames={worker.frames} rows={recorder.rows}",file=stream)
                        traceback.print_stack(frame,file=stream)
                    del frame

    def count_fps():
        text = window.fps_label.text().split()[0]
        if text.isdigit():
            paints.append(int(text))
    window.fps_timer.timeout.connect(count_fps)

    def update(status, **fields):
        if gaps:
            delays["p99_ms"] = round(sorted(gaps)[int(.99 * len(gaps))],2)
        if paints:
            delays["mean_fps"] = round(sum(paints)/len(paints),2)
        if sys.platform == "win32":
            # PROCESS_MEMORY_COUNTERS (two DWORD fields followed by eight SIZE_T fields).
            counters = (ctypes.c_size_t * 10)()
            if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1),ctypes.byref(counters),ctypes.sizeof(counters)):
                delays["peak_working_set_mib"] = round(counters[8//ctypes.sizeof(ctypes.c_size_t)]/1048576,2)
        delays["peak_queue_rows_sampled"] = peak_queue
        partial = progress.with_suffix(".tmp")
        partial.write_text(json.dumps({"status": status, "elapsed_seconds": round(clock() - started, 2),
                                       "expected_frames": total, "parsed_frames": worker.frames,
                                       "written_frames": recorder.rows, "worker_errors": worker_errors,
                                       "ui": delays, **fields}, indent=2), encoding="utf-8")
        partial.replace(progress)

    def heartbeat():
        nonlocal last_tick, last_progress, sequence_index, peak_queue
        peak_queue = max(peak_queue,recorder.pending.qsize())
        now = clock()
        gap = (now - last_tick) * 1000
        if gap > 100:
            with (directory/"ui-gaps.jsonl").open("a",encoding="utf8") as stream:
                print(json.dumps(dict(elapsed=round(now-started,3),gap_ms=round(gap,2),
                                      frames=worker.frames,rows=recorder.rows,
                                      queued=recorder.pending.qsize(),phase=sequence_index)),file=stream)
        gaps.append(gap)
        delays["max_ms"] = round(max(delays["max_ms"], gap), 2)
        for limit in (100, 500, 1000):
            if gap > limit:
                delays[f"over_{limit}_ms"] += 1
        last_tick = now
        if now - last_progress >= 30:
            update("recording")
            last_progress = now
        # Periodically inspect historical data in a single plot, then resume live.
        index = int((now - started) // 10)
        if index != sequence_index and worker.frames > RATE * 3:
            sequence_index = index
            panel = window.panels[0]
            latest = window.buffer.latest_ts()
            if index % 4 == 1:
                panel.set_time_view(max(0, latest - 4), latest - 1)
            elif index % 4 == 2 and not panel.follow.isChecked():
                panel.follow.click()
        if worker.frames >= total and now - started >= seconds:
            timer.stop()
            app.exit(0)
        elif recorder.error or worker_errors or now - started > seconds + virtual.suspended_seconds + 30:
            timer.stop()
            app.exit(1)

    timer = QtCore.QTimer()
    timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
    timer.timeout.connect(heartbeat)
    timer.start(50)
    virtual = VirtualSerial(total)
    with patch("infinilog.serial.Serial", return_value=virtual):
        recorder.start()
        worker.start()
        watcher = threading.Thread(target=watch_ui, daemon=True)
        watcher.start()
        try:
            result = app.exec()
        finally:
            finished.set()
            watcher.join(1)
        timer.stop()
        elapsed = clock() - started
        if window.worker is worker:
            worker.stop()
        if window.worker is worker and not worker.wait(10000):
            raise RuntimeError("Serial worker did not stop")
        recorder.finish()
        recorder.join(60)
        if recorder.is_alive():
            raise RuntimeError("CSV recorder did not finish")
        window.worker = None
        window.csv_job = None
        window._save_history()
        window.close()
    if result or recorder.error or worker_errors:
        update("failed", recorder_error=recorder.error)
        return 1
    update("verifying", sampling_seconds=round(elapsed, 2))
    try:
        verified = verify(csv_path, total)
    except (OSError, ValueError, StopIteration) as exc:
        update("failed", verification_error=str(exc))
        return 1
    update("passed", sampling_seconds=round(elapsed, 2), verified_frames=verified,
           csv_bytes=csv_path.stat().st_size, csv_path=csv_path.name)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=14400)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mixed", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 14400:
        parser.error("Seconds must be 1–14400 to keep sequence numbers exact as float32")
    keep_awake = None
    if sys.platform == "win32":
        keep_awake = ctypes.windll.kernel32.SetThreadExecutionState
        keep_awake.argtypes = [ctypes.c_uint]
        keep_awake.restype = ctypes.c_uint
        if not keep_awake(0x80000001):
            raise SystemExit("Could not request the temporary system wake lock")
    try:
        raise SystemExit(run(args.seconds, args.output, args.mixed))
    finally:
        if keep_awake is not None:
            keep_awake(0x80000000)

