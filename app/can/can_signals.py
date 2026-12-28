"""Read-only, declarative CAN decoders. No plugins execute Python."""
import json
from pathlib import Path


def load_decoder(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Maximum 64 KiB")
    doc = json.loads(raw.decode("utf-8-sig"))
    return validate_decoder(doc)


def validate_decoder(doc):
    fields = doc.get("signals") if isinstance(doc, dict) else None
    if not isinstance(fields, list) or not 1 <= len(fields) <= 128 or doc.get("version") != 1:
        raise ValueError("Expected version 1 with 1–128 signals")
    seen = set()
    for f in fields:
        if not isinstance(f, dict):
            raise ValueError("Invalid signal")
        for k in ("id", "start", "bits"):
            if type(f.get(k)) is not int:
                raise ValueError(k)
        for k in ("extended", "signed"):
            if type(f.get(k, False)) is not bool:
                raise ValueError(k)
        if not 0 <= f["id"] <= (0x1fffffff if f.get("extended") else 2047):
            raise ValueError("ID")
        if not 1 <= f["bits"] <= 32 or not 0 <= f["start"] <= 512-f["bits"]:
            raise ValueError("Bit range")
        if f.get("endian", "big") not in ("big", "little"):
            raise ValueError("endian")
        for k in ("scale", "offset"):
            v = f.get(k, 0)
            if type(v) not in (int, float) or not -1e15 <= v <= 1e15:
                raise ValueError(k)
        for k in ("name", "unit"):
            text = f.get(k, "")
            if not isinstance(text, str) or not text.isprintable() or len(text)>48:
                raise ValueError(k)
        key = f["id"], f.get("extended", False), f.get("name")
        if not key[-1] or key in seen:
            raise ValueError("Missing or duplicate signal name")
        seen.add(key)
    return fields


def decode(row, fields):
    if not fields or row["remote"]:
        return []
    raw = bytes.fromhex(row["data"])
    result = []
    for f in fields:
        if f["id"] != row["id"] or f.get("extended",False) != row["extended"]:
            continue
        start, bits = f["start"], f["bits"]
        if start+bits > 8*len(raw):
            continue
        order = f.get("endian", "big")
        shift = start if order == "little" else len(raw)*8-start-bits
        v = int.from_bytes(raw, order) >> shift & ((1 << bits)-1)
        if f.get("signed") and v >= 1 << (bits-1):
            v -= 1 << bits
        result.append(dict(name=f["name"], value=v*f.get("scale",1)+f.get("offset",0),
                           unit=f.get("unit","")))
    return result
