"""Accelerated four-hour-equivalent FireWater test, including CSV and stream verification."""
import csv
import tempfile
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infinilog import SerialWorker, CsvExport, ChannelBuffer
from app.core.data_bus import LiveStream


def run(folder):
    rate = 50
    total = rate * 4 * 3600
    worker = SerialWorker(ChannelBuffer(3), "simulation", 115200, "FireWater", sample_rate=rate)
    stream = worker.stream = LiveStream(8192)
    path = Path(folder) / "firewater.csv"
    job = worker.recorder = CsvExport(str(path), ("seq", "value", "negative"))
    started = time.monotonic()
    job.start()
    cursor = 0
    try:
        for start in range(0, total, 500):
            raw = "".join(f"seq:{i},{i%77},{-i}\n" for i in range(start,start+500)).encode()
            frames = worker.parser.feed(raw)
            worker._append_batch(frames, (start+500)/rate)
            batch = stream.read(cursor, 500)
            if batch["missed"] or [f[0] for _, f in batch["items"]] != list(range(start,start+500)):
                raise ValueError(f"Stream mismatch at {start}")
            cursor = batch["cursor"]
            while job.pending.qsize() > 100 and job.is_alive():
                time.sleep(.005)
            if job.error:
                raise ValueError(job.error)
    finally:
        job.finish()
        job.join(60)
    if job.is_alive() or job.error or worker.frames != total:
        raise ValueError(job.error or "Capture incomplete")
    count = 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.reader(file)
        next(rows)
        for i, row in enumerate(rows):
            stamp, *values = map(float, row)
            if abs(stamp - (i+1)/rate) > 1e-5 or values != [i, i%77, -i]:
                raise ValueError(f"CSV mismatch at {i}: {row}")
            count += 1
    if count != total:
        raise ValueError(f"Expected {total} rows, got {count}")
    print(dict(verified=count, rust_batches=worker.parser.native_batches, seconds=time.monotonic()-started))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(folder)
