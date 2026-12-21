"""Live streams and shared snapshot reads. Providers own their locks and return stable snapshots."""
from threading import RLock, Condition
import time


class SnapshotBus:
    def __init__(self):
        self._lock = RLock()
        self._readers = {}
        self.streams = {name: LiveStream(8192) for name in ("serial", "can")}

    def register(self, name, reader):
        if not callable(reader):
            raise TypeError("A snapshot provider must be callable")
        with self._lock:
            if name in self._readers:
                raise ValueError("Duplicate source")
            self._readers[name] = reader

    def unregister(self, name):
        with self._lock:
            self._readers.pop(name, None)

    def read(self, name, *args, **kwargs):
        with self._lock:
            reader = self._readers[name]
        return reader(*args, **kwargs)

    def collect(self, requests):
        # Never hold the registry lock across a provider or a buffer copy.
        with self._lock:
            selected = [(name, self._readers[name], args) for name, args in requests.items()]
        return {"captured_at": time.time(),
                "sources": {name: reader(*args) for name, reader, args in selected}}

class LiveStream:
    """Bounded fan-out log. Each consumer owns its cursor, never the acquisition thread."""
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("Positive capacity required")
        self.capacity = capacity
        self._ring = [None] * capacity
        self._seq = self._floor = 0
        self._ready = Condition()

    def clear(self):
        with self._ready:
            self._ring = [None] * self.capacity
            self._floor = self._seq

    def publish(self, batch):
        if not batch:
            return
        with self._ready:
            for item in batch:
                self._ring[self._seq % self.capacity] = item
                self._seq += 1
            self._ready.notify_all()

    @property
    def sequence(self):
        with self._ready:
            return self._seq

    def read(self, after, limit=200, timeout=0):
        if not 1 <= limit <= 1000 or after < 0 or not 0 <= timeout <= 1:
            raise ValueError("Invalid stream request")
        with self._ready:
            if after > self._seq:
                raise ValueError("Cursor from another session")
            if timeout and after == self._seq:
                self._ready.wait_for(lambda: self._seq > after, timeout)
            first = max(after, self._floor, self._seq - self.capacity)
            stop = min(first + limit, self._seq)
            items = [self._ring[i % self.capacity] for i in range(first, stop)]
            return dict(after=after, cursor=stop, latest=self._seq, missed=first-after, items=items)
