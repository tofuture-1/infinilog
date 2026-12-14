"""Peak-preserving display sampling independent of Qt."""
import math
import numpy as np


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
