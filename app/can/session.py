"""Single-writer CAN history and immutable read snapshots. No Qt dependency."""
from collections import Counter, deque
from itertools import islice
import time
from app.can.can_signals import decode


def frame_seconds(frame, nominal, data_rate, brs=True):
    """Unstuffed estimate including the interframe gap, excluding errors."""
    length = len(bytes.fromhex(frame["data"]))
    overhead = 67 if frame["extended"] else 47
    if frame["fd"] and brs:
        return overhead / nominal + (length * 8 + (17 if length <= 16 else 21)) / data_rate
    return (overhead + length * 8 + (21 if frame["fd"] else 0)) / nominal


CAPACITY = 100_000


class CanSession:
    def __init__(self):
        self.frames = deque(maxlen=CAPACITY)
        self.ids = Counter()
        self.latest_by_id = {}
        self.load = deque()
        self.stream = None
        self.clear(False)

    def clear(self, connected):
        self.snapshot = ({"connected": connected, "total": 0}, (), (), ())
        self.generation = getattr(self,"generation",0)+1
        self.frames.clear()
        self.ids.clear()
        self.latest_by_id.clear()
        self.load.clear()
        self.total = 0
        self.anomalies = 0
        self._decoder = None
        if self.stream is not None:
            self.stream.clear()

    def append(self, row, nominal, data_rate):
        self.total += 1
        wall = time.time() + (row["ts"]-time.monotonic())
        stamp = time.strftime("%H:%M:%S",time.localtime(wall)) + f".{int(wall*1000)%1000:03d}"
        bus = ("FD BRS" if row["brs"] else "CAN FD") if row["fd"] else "CAN"
        row = dict(row, seq=self.total, time=stamp, received_at=wall, bus=bus,
                   valid=not bool(row.get("anomaly")),
                   length=len(bytes.fromhex(row["data"])))
        self.frames.append(row)
        if self.stream is not None:
            self.stream.publish((dict(row),))
        if row.get("anomaly"):
            self.anomalies += 1
            return row
        key = row["id"], row["extended"]
        self.ids[key] += 1
        previous = self.latest_by_id.get(key)
        delta = round((row["ts"]-previous[0]["ts"])*1000, 3) if previous else None
        if not previous and len(self.latest_by_id) >= 512:
            self.latest_by_id.pop(next(iter(self.latest_by_id)))
        self.latest_by_id[key] = (row, delta)
        now = row["ts"]
        self.load.append((now, frame_seconds(row, nominal, data_rate, row["brs"])))
        self._trim_load(now)
        return row

    def _trim_load(self, now):
        while self.load and now - self.load[0][0] >= 1:
            self.load.popleft()

    def publish(self, status, decoder):
        old, frames, counts, summary = self.snapshot
        changed = old["total"] != self.total
        if changed:
            frames = tuple(self.frames)
            counts = tuple(self.ids.items())
        if changed or self._decoder is not decoder:
            summary = tuple(dict(id=k[0], extended=k[1], count=self.ids[k], seq=r["seq"],
                                 delta_ms=delta, data=r["data"], signals=decode(r, decoder))
                            for k, (r, delta) in sorted(self.latest_by_id.items()))
            self._decoder = decoder
        status["anomalies"] = self.anomalies
        status["valid_frames"] = self.total - self.anomalies
        status["oldest_seq"] = frames[0]["seq"] if frames else None
        status["groups_limited"] = len(self.ids) > 512
        self.snapshot = (status, frames, counts, summary)
        return summary

    def read_can(self, path, query):
        snapshot = self.snapshot
        status, frames, counts = snapshot[:3]
        result = dict(status,source="can",endpoint=path)
        if path == "/can/analysis":
            from app.can.analysis import analyze
            result.update(analyze(status, frames))
        elif path == "/can/summary":
            result["groups"] = snapshot[3] if len(snapshot)>3 else ()
        elif path == "/can/statistics":
            result["ids"] = [dict(id=key[0],extended=key[1],count=n) for key,n in counts]
        elif path == "/can/frames":
            limit = int(query.get("limit",["200"])[0])
            if not 1 <= limit <= 1000:
                raise ValueError("limit")
            after = int(query.get("after",["0"])[0])
            ident = int(query["id"][0], 0) if "id" in query else None
            forward = "after" in query
            source = frames if forward else reversed(frames)
            matches = (r for r in source if (not forward or r["seq"] > after)
                       and (ident is None or r["id"] == ident))
            batch = list(islice(matches, limit))
            result["frames"] = batch if forward else batch[::-1]
        return result
