"""Peak-preserving display sampling independent of Qt."""
import math
import ctypes
import sys
from pathlib import Path
import numpy as np


def _load_core():
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / "build"
    try:
        fn = ctypes.CDLL(str(root / "infinilog_core.dll")).peaks_v1
        size = ctypes.c_size_t
        fn.argtypes = [ctypes.c_void_p, size, size, size, ctypes.c_void_p, size]
        fn.restype = ctypes.c_bool
        return fn
    except (OSError, AttributeError):
        return None


_native = _load_core()


def engine_name():
    return "Rust + NumPy" if _native else "NumPy"


def peak_samples(ts: np.ndarray, data: np.ndarray, max_points: int):
    """按通道保留分桶极值的原始时间，以及端点和缺失值断点。"""
    if ts.size <= max_points:
        return ts, data
    has_gaps = not np.isfinite(data).all()
    points_per_bucket = 3 if has_gaps else 2
    step = math.ceil((ts.size - 2) / ((max_points - 2) // points_per_bucket))
    if (_native and not has_gaps and data.dtype == np.float32 and data.flags.c_contiguous
            and data.flags.aligned and data.shape[1] == ts.size and step <= 32):
        width = 2 + 2 * ((ts.size - 3) // step + 1)
        idx = np.empty((data.shape[0], width), dtype=np.uintp)
        if _native(data.ctypes.data, data.shape[0], ts.size, step, idx.ctypes.data, idx.size):
            return ts[idx], np.take_along_axis(data, idx, axis=1)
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


def sparse_edges(buffer, start, end, channels, ts, data):
    """Pad a clipped line and mark large timestamp gaps in a drawing copy."""
    left = (buffer.nearest_sample(start, -np.inf, np.nextafter(start, -np.inf))
            if ts is None or ts[0] > start else None)
    right = (buffer.nearest_sample(end, np.nextafter(end, np.inf), np.inf)
             if ts is None or ts[-1] < end else None)
    if ts is None and (left is None or right is None):
        return None, None

    # Infer spacing before extrema sampling, which changes the time intervals.
    intervals = np.diff(ts) if ts is not None else np.empty(0)
    # Contiguous blocks avoid phase-locking to a periodic burst pattern.
    steps = intervals
    if intervals.size > 1024:
        offsets = np.linspace(0, intervals.size - 128, 8, dtype=int)
        steps = np.concatenate([intervals[i:i+128] for i in offsets])
    if intervals.size < 3:
        # Look outside a tiny viewport for independent evidence of cadence.
        nearby = []
        for sample, direction in ((left, -1), (right, 1)):
            if sample is None:
                continue
            x = sample[0]
            bound = np.nextafter(x, direction * np.inf)
            other = (buffer.nearest_sample(x, -np.inf, bound) if direction < 0
                     else buffer.nearest_sample(x, bound, np.inf))
            if other:
                nearby.append(abs(x - other[0]))
            if ts is not None:
                nearby.append(abs(x - (ts[0] if direction < 0 else ts[-1])))
        steps = np.concatenate((steps, nearby))
    positive = steps[steps > 0]
    limit = 3 * float(np.median(positive)) if positive.size else .1
    if positive.size >= 8:
        # Bursty timestamps can alternate many tiny steps with one scheduler
        # tick. Exclude the largest candidate gap, then allow routine jitter.
        ordered = np.sort(positive)
        regular = ordered[:-1]
        limit = max(limit, 3 * float(regular[int(.95 * (regular.size - 1))]))
        if regular[regular.size // 2] < .5 * regular.mean():
            limit = max(limit, 3 * float(regular[-1]))
    # A zoomed view may contain just one boundary between regular batches.
    # Only widen the threshold when several comparable intervals recur nearby.
    if intervals.size < 512 and hasattr(buffer, "nearby_timestamps"):
        edges = [intervals.max(initial=0)]
        if ts is None:
            edges.append(right[0] - left[0])
        else:
            if left:
                edges.append(ts[0] - left[0])
            if right:
                edges.append(right[0] - ts[-1])
        if max(edges) > limit:
            context = np.diff(buffer.nearby_timestamps(start + (end - start) / 2))
            longer = context[context > limit]
            if longer.size >= 4:
                typical = float(np.median(longer))
                similar = longer[(longer >= .75 * typical) & (longer <= 1.25 * typical)]
                if similar.size >= 4:
                    limit = max(limit, 1.5 * typical)
    if ts is None:
        if right[0] - left[0] > limit:
            return None, None
        return (np.array([left[0], right[0]]),
                np.stack([left[1], right[1]])[:, list(channels)].T)

    breaks = np.flatnonzero(intervals > limit)
    if breaks.size:
        mid = ts[breaks] + intervals[breaks] * .5
        ts = np.insert(ts, breaks + 1, mid)
        data = np.insert(data, breaks + 1, np.nan, axis=1)
    times, values = [ts], [data]
    if left and ts[0] - left[0] <= limit:
        times.insert(0, [left[0]])
        values.insert(0, left[1][list(channels), None])
    if right and right[0] - ts[-1] <= limit:
        times.append([right[0]])
        values.append(right[1][list(channels), None])
    if len(times) == 1:
        return ts, data
    return np.concatenate(times), np.concatenate(values, axis=1)


def display_samples(buffer, start, end, channels, ts, data, max_points):
    ts, data = sparse_edges(buffer, start, end, channels, ts, data)
    return peak_samples(ts, data, max_points) if ts is not None else None
