"""Bounded evidence for local clients. Host arrival intervals are not bus timing."""
from collections import Counter, defaultdict
from statistics import median
import time


def analyze(status, frames):
    recent = frames[-4096:]
    groups = defaultdict(list)
    invalid = Counter()
    for row in recent:
        if row.get("anomaly"):
            invalid[row["anomaly"]] += 1
        elif not row.get("direction") and not row.get("remote"):
            groups[row["id"], row["extended"]].append(row)
    now = time.monotonic()
    latest = recent[-1]["ts"] if recent else None
    result = []
    for (ident, ext), rows in sorted(groups.items(), key=lambda x: -len(x[1]))[:64]:
        intervals = [(b["ts"] - a["ts"])*1000 for a, b in zip(rows, rows[1:])]
        lengths = sorted({r["length"] for r in rows})
        typical = median(intervals) if intervals else None
        flags = []
        if len(lengths) > 1:
            flags.append("variable_length")
        if len(intervals) >= 5 and typical > 0 and max(intervals) > 4 * typical:
            flags.append("arrival_gap")
        if any(dt < 0 for dt in intervals):
            flags.append("time_reversal")
        age = max(0., now-rows[-1]["ts"])
        if status.get("connected") and typical is not None and len(intervals) >= 5 and age > max(1., typical*.01):
            flags.append("silent_after_periodic_rx")
        result.append(dict(age_ms=round(age*1000, 2), id=ident, extended=ext, count=len(rows), lengths=lengths,
                           median_ms=typical, max_ms=max(intervals, default=None),
                           flags=flags, last_seq=rows[-1]["seq"]))
    profiles = []
    findings = []

    def report(code, config, seq, extra, suggestion):
        findings.append(dict(code=code, model=config["model"], rx_id=config["rx_id"],
                             motor_id=config["motor_id"], seq=seq, evidence=extra, next_check=suggestion))

    owners = Counter(c["rx_id"] for c in status.get("profiles", ()))
    for config in status.get("profiles", ()):
        matching = groups.get((config["rx_id"], False), ())
        samples = [r for r in matching if not r["fd"] and r["length"] == 8 and not r.get("parameter_reply")]
        if "display_ranges" in config:
            samples = [r for r in samples if bytes.fromhex(r["data"])[0] & 15 == config["motor_id"]]
        else:
            samples = [r for r in samples if int.from_bytes(bytes.fromhex(r["data"])[:2], "big") < 8192]
        rx = config["rx_id"]
        last = samples[-1] if samples else None
        if owners[rx] > 1:
            report("shared_configured_rx", config, None, {"profiles": owners[rx]},
                   "Check shared master IDs and model mappings. Shared RX alone is not a collision.")
        if not samples:
            code = "format_or_id_mismatch" if matching else "rx_not_in_window"
            report(code, config, matching[-1]["seq"] if matching else None,
                   {"rx_count": len(matching), "observed_lengths": sorted({r["length"] for r in matching})},
                   "Check RX ID, motor number, standard frame format and retained time window.")
        elif status.get("connected") and now-last["ts"] > 1:
            report("stale_feedback", config, last["seq"], {"age_ms": round(1000*(now-last["ts"]), 1)},
                   "Compare the last matching timestamp with other active IDs.")
        if samples and "display_ranges" in config:
            from app.plugins.motor_protocol import FAULTS
            state = bytes.fromhex(last["data"])[0] >> 4
            if state >= 8:
                report("dm_status", config, last["seq"],
                       {"status": state, "meaning": FAULTS.get(state, ("", "Unknown"))[1]},
                       "Confirm the selected motor and master ID, then check the drive status manual.")
            elif state not in (0, 1):
                report("unexpected_status", config, last["seq"], {"status": state},
                       "Verify firmware and feedback layout before interpreting this ID.")
            for register, value in zip(("PMAX","VMAX","TMAX"), config["display_ranges"]):
                readback = config.get("registers", {}).get(register)
                if readback is not None and abs(float(readback)-value) > .00051:
                    report("range_mismatch", config, last["seq"],
                           {"register": register, "display": value, "readback": readback},
                           "Verify this readback belongs to the selected motor before applying local scaling.")
        profiles.append(dict(model=config["model"], rx_id=config["rx_id"], candidate_samples=len(samples),
                             last_seq=samples[-1]["seq"] if samples else None,
                             age_ms=round(1000*max(0, now-samples[-1]["ts"]), 2) if samples else None))
    warnings = []
    if not status.get("connected"):
        warnings.append("offline_snapshot")
    if status.get("dropped"):
        warnings.append("adapter_queue_drops")
    if not groups:
        warnings.append("no_valid_rx_in_window")
    if status.get("load", 0) >= .8:
        warnings.append("high_estimated_load")
    if invalid:
        warnings.append("invalid_frames")
    if latest is not None and status.get("connected") and now-latest > 1:
        warnings.append("no_recent_frames")
    return dict(last_frame_age_ms=None if latest is None else round(max(0, now-latest)*1000, 2),
                findings=findings, configured_matches=profiles, window=len(recent), groups=result, truncated=len(groups)>64,
                invalid=dict(invalid), warnings=warnings,
                note="Latest 4096 frames, top 64 RX data IDs. Host timing and variable lengths cannot prove ID conflicts or frame loss. Load is estimated.")
