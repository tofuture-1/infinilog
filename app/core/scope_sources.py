"""Bounded CAN readers and measurements. All mutations run on the GUI thread."""
import math
import time
import numpy as np

from app.core.acquisition import ChannelBuffer
from app.core.scope_clock import ScopeClock
from app.can.can_signals import decode, validate_decoder
from app.plugins.motor_protocol import feedback, dji_output, REDUCTIONS, DM_NAMES

FIELDS = {
    "dm": ("position rad", "speed rad/s", "torque N·m", "MOS °C", "rotor °C", "status"),
    "dji": ("angle °", "rpm", "current raw", "temp °C", "encoder", "output rpm", "output °"),
}
MODELS = ("M3508", "M2006", "GM6020")


def number(value, low, high, integer=False):
    if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
        raise ValueError("Out of range")
    return value


def normalized(spec):
    if not isinstance(spec, dict):
        raise ValueError("Expected source object")
    kind = spec.get("kind")
    if kind == "math":
        result = dict(kind=kind, a=number(spec.get("a"), 0, 31, True),
                    b=number(spec.get("b", -1), -1, 31, True),
                    scale=number(spec.get("scale", 1), -1e6, 1e6),
                    offset=number(spec.get("offset", 0), -1e9, 1e9),
                    unit=str(spec.get("unit",""))[:12])
        name = str(spec.get("name") or "").strip()[:32]
        if name:
            result["name"] = name
        color = str(spec.get("color") or "")
        if len(color) == 7 and color.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in color[1:]):
            result["color"] = color
        if spec.get("display") == "bar":
            result["display"] = "bar"
        return result
    if kind == "signal":
        f = validate_decoder({"version":1, "signals":[spec.get("signal")]})[0]
        return dict(kind="signal",signal=f.copy(),rx=f["id"],field=0,motor=0)
    if kind not in ("dm", "dji"):
        raise ValueError("Unknown motor source")
    dm = kind == "dm"
    model = number(spec.get("model", 0), 0, len(DM_NAMES)-1 if dm else 2, True)
    motor = number(spec.get("motor"), 0 if dm else 1, 15 if dm else (7 if model == 2 else 8), True)
    address = number(spec.get("rx"), 0, 2047, True) if dm else (0x204 if model == 2 else 0x200)+motor
    limits = spec.get("limits", []) if dm else []
    if not isinstance(limits,list) or len(limits) != (3 if dm else 0):
        raise ValueError("Check P/V/T limits")
    return dict(kind=kind, model=model, motor=motor, rx=address,
                field=number(spec.get("field"), 0, len(FIELDS[kind])-1, True),
                limits=[number(x, 1e-8, 1e9) for x in limits],
                ratio=1 if dm else number(spec.get("ratio",REDUCTIONS[model]), .001, 1e5),
                direction=number(spec.get("direction",1), -1, 1, True) or 1)


def label(s):
    if s["kind"] == "math":
        if s.get("name"):
            return f"{s['name']} {s['unit']}".strip()
        sub = f"−CH{s['b']+1}" if s["b"] >= 0 else ""
        text = f"CH{s['a']+1}{sub}"
        if s["scale"] != 1:
            text = f"({text})×{s['scale']:g}"
        if s["offset"]:
            text += f"{s['offset']:+g}"
        return f"{text} {s['unit']}".strip()
    if s["kind"] == "signal":
        field = s["signal"]
        return f"CAN 0x{s['rx']:X} · {field['name']} {field.get('unit','')}"
    model = DM_NAMES[s["model"]] if s["kind"] == "dm" else MODELS[s["model"]]
    return f"{model} {s['motor']}@{s['rx']:03X} · {FIELDS[s['kind']][s['field']]}"


def key(s):
    if s["kind"] == "signal":
        f = s["signal"]
        return ("signal", *(f.get(k) for k in ("id","name","extended","signed","start","bits","endian","scale","offset","unit")))
    return (s["kind"], s["model"], s["motor"], s["rx"], tuple(s["limits"]), s["ratio"], s["direction"])


class MotorBuffer:
    def __init__(self, spec):
        self.spec = spec
        self.buffer = ChannelBuffer(1 if spec["kind"]=="signal" else len(FIELDS[spec["kind"]]), 32768)
        self.last = None
        self.gaps = self.skipped = self.wraps = 0

    def add(self, row):
        s = self.spec
        dm = s["kind"] == "dm"
        if s["kind"]=="signal":
            if row.get("anomaly") or row.get("direction"):
                return
            values = decode(row,[s["signal"]])
            data = [values[0]["value"]] if values else None
        else:
            data = feedback(row, dm, s["motor"], s["limits"])
        if data is None:
            return
        t = row["ts"]
        if self.last and t < self.last[0]:
            self.skipped += 1
            return
        gap = self.last and t-self.last[0] >= 1
        if gap:
            self.gaps += 1
            self.buffer.append(np.full(self.buffer.channels, np.nan), self.last[0]+.001)
        if s["kind"] == "dji":
            data = dji_output(data,s["model"],s["ratio"]*s["direction"],
                              self.last[1] if self.last and not gap else None)
        self.last = (t,data)
        if self.buffer.count == self.buffer.capacity:
            self.wraps += 1
        self.buffer.append(np.asarray(data), t)


class ScopeSources:
    def __init__(self, main):
        self.main = main
        self.stream = main.data_bus.streams["can"]
        self.reset()
        main.data_bus.register("scope", self.read)

    def reset(self):
        self.missed = 0
        self.cursor = self.stream.sequence
        self.motors = {}
        self.clock = ScopeClock(time.monotonic())
        self.anchor = None
        self.generation = None
        self.errors = 0

    @property
    def origin(self):
        return self.clock.origin

    def update(self):
        worker = self.main.worker
        start = getattr(worker, "_t0", None)
        if start and self.anchor != start:
            self.clock = ScopeClock(time.monotonic() - (time.perf_counter()-start) - worker.time_offset)
            self.anchor = start
        pair = getattr(worker, "clock_pair", None)
        if start and pair is not None:
            self.clock = self.clock.observe(*pair)
        specs = {key(s):s for p in self.main._all_panels() for s in p.sources
                 if s["kind"] != "math" and self.main.extension_active(":can")
                 and (s["signal"] in self.main.can_panel.decoder if s["kind"] == "signal"
                      else self.main.extension_active(":motor-"+s["kind"]))}
        self.motors = {k:m for k,m in self.motors.items() if k in specs}
        if not specs:
            self.cursor = self.stream.sequence
            return
        generation = self.main.can_panel.session.generation
        if self.generation != generation:
            self.generation = generation
            self.motors.clear()
        by_id = {}
        for k,s in specs.items():
            if k not in self.motors:
                self.motors[k] = MotorBuffer(s)
            by_id.setdefault(s["rx"], []).append(self.motors[k])
        if self.cursor == self.stream.sequence:
            return
        for _ in range(4):
            batch = self.stream.read(self.cursor, 1000)
            self.cursor = batch["cursor"]
            self.missed += batch["missed"]
            if batch["missed"]:
                for m in self.motors.values():
                    m.last = None
                    m.buffer.reset()
            for row in batch["items"]:
                for motor in by_id.get(row["id"], ()):
                    try:
                        motor.add(row)
                    except (ValueError, IndexError, OverflowError, TypeError, KeyError):
                        self.errors += 1
            if self.cursor == batch["latest"]:
                break

    def bounds(self, panel):
        out = []
        for s in panel.sources:
            motor = self.motors.get(key(s)) if s["kind"] != "math" else None
            if motor and motor.last:
                out.append((float(self.clock.to_plot(motor.buffer.oldest_ts())),
                            float(self.clock.to_plot(motor.last[0]))))
        return out

    def read(self, s, a, b):
        if s["kind"] == "math":
            channels = [s["a"]] + ([s["b"]] if s["b"] >= 0 else [])
            if max(channels) >= self.main.buffer.channels:
                return None, None
            t,y = self.main.data_bus.read("serial",a,b,channels=channels)
            if t is None:
                return None,None
            return t, (y[0].astype(float) - (y[1] if len(channels)>1 else 0))*s["scale"]+s["offset"]
        m = self.motors.get(key(s))
        if not m:
            return None,None
        t,y = m.buffer.snapshot_range(self.clock.to_host(a),self.clock.to_host(b),channels=[s["field"]])
        return (self.clock.to_plot(t),y[0]) if t is not None else (None,None)

    def series(self, panel, a, b):
        channels = sorted(i for i in panel.channel_indices if i < self.main.buffer.channels)
        if channels:
            t,y = self.main.data_bus.read("serial",a,b,channels=channels)
            if t is not None:
                for i,c in enumerate(channels):
                    yield f"CH{c+1} · {self.main.channel_names[c]}",t,y[i],"serial"
        for s in panel.sources:
            t,y = self.read(s,a,b)
            if t is not None:
                yield label(s),t,y,s["kind"]

    def quality(self):
        worker,job,can = self.main.worker,self.main.csv_job,self.main.can_panel
        return dict(clock_correction_ms=self.clock.correction_ms,
                    serial_frames=getattr(worker,"frames",0),resyncs=getattr(getattr(worker,"parser",None),"resyncs",0),
                    csv_rows=job.rows if job else 0, queued=job.pending.qsize() if job else 0,
                    can_frames=can.total, can_dropped=can.dropped, anomalies=can.session.anomalies,
                    errors=self.errors, missed=self.missed, backlog=self.stream.sequence-self.cursor,
                    motors=[dict(rx=m.spec["rx"], id=m.spec["motor"], kind=m.spec["kind"],
                                 gaps=m.gaps, out_of_order=m.skipped, overwritten=m.wraps,
                                 age_s=round(time.monotonic()-m.last[0],3) if m.last else None)
                            for m in self.motors.values()])


def statistics(t, values):
    valid = np.isfinite(values)
    y = values[valid].astype(float)
    if not y.size:
        return {"count":0}
    x = t[valid]
    return dict(count=int(y.size), first=float(y[0]), latest=float(y[-1]), delta=float(y[-1]-y[0]),
                elapsed_s=float(x[-1]-x[0]), minimum=float(y.min()), maximum=float(y.max()),
                mean=float(y.mean()), peak_to_peak=float(np.ptp(y)), rms=math.sqrt(float(np.mean(y*y))))
