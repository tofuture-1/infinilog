"""Optional native decoders. Pass immutable bytes while ctypes releases the GIL."""
import ctypes as ct
from pathlib import Path
import sys

import numpy as np


def load():
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / "build"
    try:
        lib = ct.CDLL(str(root / "infinilog_core.dll"))
        p, n = ct.c_void_p, ct.c_size_t
        lib.justfloat_v1.argtypes = [ct.c_char_p, n, n, p, n, p]
        lib.firewater_v1.argtypes = [ct.c_char_p, n, n, p, n, p, n]
        lib.justfloat_v1.restype = lib.firewater_v1.restype = ct.c_bool
        return lib
    except (OSError, AttributeError):
        return None


LIB = load()


def justfloat(data, channels):
    spans = np.empty((len(data)//8, 2), dtype=np.uintp)
    stats = (ct.c_size_t * 3)()
    if not LIB.justfloat_v1(data, len(data), channels, spans.ctypes.data, len(spans), stats):
        return None
    used, count, invalid = stats
    # Copy each candidate so retaining a single frame never pins an entire batch.
    frames = [np.frombuffer(data, "<f4", width, start).copy() for start, width in spans[:count].tolist()]
    return used, invalid, frames


def firewater(data, channels):
    widths = np.empty(data.count(b"\n"), dtype=np.uintp)
    values = np.empty(min(len(data), len(widths)*channels), dtype=np.float32)
    if not LIB.firewater_v1(data, len(data), channels, values.ctypes.data, values.size,
                            widths.ctypes.data, widths.size):
        return None
    result = []
    start = 0
    for width in widths.tolist():
        if width:
            result.append(values[start:start+width])
            start += width
    return result
