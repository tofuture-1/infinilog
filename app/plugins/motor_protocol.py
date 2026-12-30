"""Pure feedback codecs. Motor channel numbers match the instrument card order."""
import math

# Keep indexes 0 (legacy) and 1 (custom) stable for 1.5.1/2 configurations.
# J4310 V1.2 p24 and J6248P V1.4 p21 show example readbacks, not universal defaults.
# Project indices are persistent. Append new entries only.
DM_NAMES = ("DM6248", "DM", "J4310", "J6248P", "DM4310", "DM4340", "DM6248", "DM8006", "DM8009",
            "DM4310 48V", "DM4340 48V", "DM4340P", "DM6248P", "DM8009P")
DM_RANGES = ((12.566, 20., 120.), None, (12.5, 30., 10.), (12.5, 20., 150.)) + (None,) * (len(DM_NAMES)-4)
# Editable starting points, never evidence of an actual drive's current settings.
DM_SUGGESTED = {
    4: (12.5, 30, 10), 5: (12.5, 10, 28), 6: (12.566, 20, 120),
    7: (12.5, 45, 20), 8: (12.5, 45, 54), 9: (12.5, 50, 10),
    10: (12.5, 20, 28), 11: (12.5, 30, 10), 12: (12.5, 20, 150), 13: (12.5, 30, 10),
}
DM_DOCUMENTED_READ = frozenset((2, 3, 4, 5, 9, 10, 11, 12))


FAULTS = {0:("失能","Disabled"),1:("使能","Enabled"),8:("过压","Overvoltage"),
          9:("欠压","Undervoltage"),10:("过流","Overcurrent"),11:("MOS 过温","MOS overheat"),
          12:("线圈过温","Coil overheat"),13:("通讯丢失","Comms lost"),14:("过载","Overload")}

REDUCTIONS = (3591/187, 36., 1.)
DM_ACTIONS = (0xFC, 0xFD, 0xFE, 0xFB)


def output_delta(previous, current, ratio):
    return ((current-previous+4096) % 8192-4096)*360/(8192*ratio)


def feedback(row, dm, motor, limits):
    if (row.get("parameter_reply") or row.get("anomaly") or row["extended"] or row["remote"] or row["fd"]
            or row["direction"]):
        return
    try:
        b = bytes.fromhex(row["data"])
    except (TypeError, ValueError):
        return
    if len(b) != 8:
        return
    if not dm:
        angle = int.from_bytes(b[:2], "big")
        if angle >= 8192:
            return
        return (angle * 360 / 8192, int.from_bytes(b[2:4], "big", signed=True),
                int.from_bytes(b[4:6], "big", signed=True), b[6], angle)
    if b[0] & 15 != motor:
        return
    p = int.from_bytes(b[1:3], "big")
    v = b[3] * 16 + (b[4] >> 4)
    t = (b[4] & 15) * 256 + b[5]
    return ((2*p/65535-1)*limits[0], (2*v/4095-1)*limits[1],
            (2*t/4095-1)*limits[2], b[6], b[7], b[0] >> 4)



def dji_output(data, model, ratio, previous=None):
    angle = 0. if previous is None else previous[-1]+output_delta(previous[4],data[4],ratio)
    return (*data[:3], math.nan if model==1 else data[3], data[4], data[1]/ratio, angle)

def dji_group(model, motor, value, current=False):
    """One signed slot, all other slots zero. Only for an isolated bench."""
    if model not in (0, 1, 2) or not 1 <= motor <= (7 if model == 2 else 8):
        raise ValueError("DJI model / ID")
    if type(value) is not int or not -100 <= value <= 100:
        raise ValueError("Raw test value must be within ±100")
    addresses = ((0x1fe, 0x2fe) if current else (0x1ff, 0x2ff)) if model == 2 else (0x200, 0x1ff)
    data = bytearray(8)
    data[2*((motor-1)%4):2*((motor-1)%4)+2] = value.to_bytes(2, "big", signed=True)
    return addresses[int(motor > 4)], bytes(data)
