"""Pure feedback codecs. Motor channel numbers match the instrument card order."""
import math

# Keep indexes 0 (legacy) and 1 (custom) stable for 1.5.1/2 configurations.
# J4310 V1.2 p24 and J6248P V1.4 p21 show example readbacks, not universal defaults.
DM_RANGES = ((12.566,20.,120.), None, (12.5,30.,10.), (12.5,20.,150.))
DM_NAMES = ("DM6248", "DM", "J4310", "J6248P")
FAULTS = {0:("失能","Disabled"),1:("使能","Enabled"),8:("过压","Overvoltage"),
          9:("欠压","Undervoltage"),10:("过流","Overcurrent"),11:("MOS 过温","MOS overheat"),
          12:("线圈过温","Coil overheat"),13:("通讯丢失","Comms lost"),14:("过载","Overload")}

REDUCTIONS = (3591/187, 36., 1.)
DM_ACTIONS = (0xFC, 0xFD, 0xFE, 0xFB)


def output_delta(previous, current, ratio):
    return ((current-previous+4096) % 8192-4096)*360/(8192*ratio)


def feedback(row, dm, motor, limits):
    if (row.get("anomaly") or row["extended"] or row["remote"] or row["fd"]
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
