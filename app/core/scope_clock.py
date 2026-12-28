"""Map monotonic CAN receive times onto the serial plot's time axis."""
import math
import numpy as np


class ScopeClock:
    """Immutable piecewise linear mapping, shared with background CSV snapshots.

    Anchor on the last serial sample timestamp of a USB read, not on the UI refresh.
    Only correct gradual drift. Outside the observed interval keep the nearest
    offset and continue at host speed, including when serial input stops.
    """
    def __init__(self, origin, host=None, offset=None):
        self.origin = origin
        self.host = host
        self.offset = offset
        self.plot = None if host is None else host + offset

    @property
    def correction_ms(self):
        return 0. if self.offset is None else round(float(self.offset[-1])*1000, 2)

    def observe(self, arrival, stamp):
        if not math.isfinite(arrival) or not math.isfinite(stamp):
            return self
        if self.host is None:
            return ScopeClock(self.origin, np.array([arrival]), np.array([stamp-arrival]))
        dt = arrival - self.host[-1]
        if dt < 1.0 or stamp <= self.plot[-1]:
            return self
        # Bound slope changes from scheduling stalls, bursts or device resets.
        error = stamp - arrival - self.offset[-1]
        if abs(error) > max(.25, dt * .05):
            return self
        step = max(-.025*dt, min(.025*dt, error*.65))
        return ScopeClock(self.origin, np.append(self.host[-4095:], arrival),
                          np.append(self.offset[-4095:], self.offset[-1]+step))

    def to_plot(self, monotonic):
        t = monotonic - self.origin
        if self.host is None:
            return t
        return t + np.interp(t, self.host, self.offset)

    def to_host(self, stamp):
        if self.host is None:
            return stamp + self.origin
        return (stamp - np.interp(stamp, self.plot, self.offset)) + self.origin
