"""Versioned data-only extensions. No imports, executables or user-supplied URLs."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.request import urlopen

from app.can.can_signals import load_decoder

SOURCES = (
    "https://raw.githubusercontent.com/tofuture-1/infinilog/chaos/extensions/",
    "https://gitee.com/ChaosAndAbyss/infinilog-chaos/raw/chaos/extensions/",
)
BUNDLED = Path(__file__).resolve().parents[2] / "extensions"


def version(s):
    if not isinstance(s, str) or not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", s):
        raise ValueError("Invalid version")
    return tuple(map(int, s.split(".")))


def validate(item):
    if not isinstance(item, dict) or item.get("api") != 1 or item.get("kind") not in ("decoder", "theme", "component"):
        raise ValueError("Unsupported extension API")
    if not re.fullmatch("[a-z][a-z0-9-]{1,47}", str(item.get("id", ""))) or not isinstance(item.get("id"), str):
        raise ValueError("Invalid ID")
    for key in ("name", "description"):
        if not isinstance(item.get(key), str) or not item[key].isprintable() or len(item[key]) > 200:
            raise ValueError(key)
    version(item.get("version"))
    if not re.fullmatch("[a-f0-9]{64}", str(item.get("sha256", ""))):
        raise ValueError("Invalid digest")
    return item


def catalog(data):
    entries = json.loads(data)
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError("Invalid catalogue")
    result = {}
    for entry in entries:
        key = validate(entry)["id"]
        if key in result:
            raise ValueError("Duplicate ID")
        result[key] = entry
    return result


def read_url(base, filename):
    with urlopen(base + filename, timeout=6) as r:
        if r.geturl() != base + filename:
            raise ValueError("Unexpected redirect")
        data = r.read(65537)
        if len(data) > 65536:
            raise ValueError("Limit 64 KiB")
        return data


def online_catalog(sources=SOURCES):
    errors = []
    merged = {}
    conflicts = set()
    for base in sources:
        try:
            try:
                items = catalog(read_url(base, "catalog-v2.json"))
            except OSError as exc:
                if getattr(exc, "code", 0) != 404:
                    raise
                items = catalog(read_url(base, "catalog.json"))
        except (OSError, ValueError, RecursionError) as exc:
            errors.append(str(exc))
            continue
        for key, item in items.items():
            if key in merged and item["version"] == merged[key]["version"] and item["sha256"] != merged[key]["sha256"]:
                conflicts.add(key)
            if key not in merged or version(item["version"]) > version(merged[key]["version"]):
                merged[key] = item
    if conflicts:
        raise ValueError("Conflicting mirrors: " + ", ".join(sorted(conflicts)))
    if not merged:
        raise ValueError(" / ".join(errors) or "Empty catalogue")
    return merged


def atomic_save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def verify(item, path):
    if path.stat().st_size > 65536 or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise ValueError("Checksum mismatch")
    if item["kind"] == "decoder":
        return load_decoder(path)
    data = json.loads(path.read_bytes())
    if item["kind"] == "component":
        if not isinstance(data, dict) or data.keys() - {"style","min","max","unit","color","precision"}:
            raise ValueError("Invalid meter fields")
        if data.get("style") not in ("arc","bar") or not all(
                type(data.get(k)) in (int,float) and -1e9 <= data[k] <= 1e9 for k in ("min","max")):
            raise ValueError("Invalid meter")
        if data["max"] - data["min"] < 1e-6 or type(data.get("precision")) is not int or not 0 <= data["precision"] <= 6:
            raise ValueError("Invalid range or precision")
        if not isinstance(data.get("unit"), str) or len(data["unit"])>24 or not data["unit"].isprintable():
            raise ValueError("Invalid unit")
        if "color" in data and not re.fullmatch("#[0-9a-fA-F]{6}", str(data["color"])):
            raise ValueError("Invalid meter color")
        return data
    keys = ("accent", "surface", "edge", "plot")
    if not isinstance(data, dict) or any(not re.fullmatch("#[0-9a-fA-F]{6}", str(data.get(k))) for k in keys):
        raise ValueError("Invalid colors")
    for k, maximum in (("radius", 14), ("padding", 8)):
        if type(data.get(k, 4)) is not int or not 0 <= data.get(k, 4) <= maximum:
            raise ValueError(k)
    return data


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.builtin = {k: v for k, v in catalog((BUNDLED / "catalog-v2.json").read_bytes()).items() if v.get("bundled") is True}
        self.available = catalog((BUNDLED / "catalog-v2.json").read_bytes())
        self.installed = dict(self.builtin)
        self.errors = []
        for path in self.root.glob("*/current.json"):
            try:
                item = validate(json.loads(path.read_bytes()))
                key = item["id"]
                if key != path.parent.name or (key in self.builtin and item["kind"] != self.builtin[key]["kind"]):
                    raise ValueError("ID mismatch")
                if key in self.builtin and version(item["version"]) <= version(self.builtin[key]["version"]):
                    continue
                verify(item, self.payload(item))
                self.installed[key] = item
            except (OSError, ValueError, RecursionError) as exc:
                self.errors.append(str(exc))

    def payload(self, item):
        validate(item)
        if item == self.builtin.get(item["id"]):
            return BUNDLED / (item["id"] + ".json")
        return self.root / item["id"] / (item["sha256"] + ".json")

    def download(self, item, sources=SOURCES):
        key = validate(item)["id"]
        errors = []
        for base in sources:
            try:
                data = read_url(base, key + ".json")
                if hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise ValueError("Checksum mismatch")
                return data
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        raise ValueError(" / ".join(errors))

    def install(self, item, data):
        key = validate(item)["id"]
        old = self.installed.get(key)
        if old and (old["kind"] != item["kind"] or version(old["version"]) >= version(item["version"])):
            raise ValueError("Expected newer compatible version")
        if len(data) > 65536 or hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("Checksum mismatch")
        path = self.payload(item)
        atomic_save(path, data)
        try:
            verify(item, path)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        pointer = path.parent / "current.json"
        if old:
            atomic_save(path.parent / "previous.json", json.dumps(old).encode())
        atomic_save(pointer, json.dumps(item).encode())
        self.installed[key] = item

    def rollback(self, key):
        current = self.installed[key]
        folder = self.root / key
        previous = validate(json.loads((folder / "previous.json").read_bytes()))
        if previous["id"] != key or previous["kind"] != current["kind"]:
            raise ValueError("Incompatible rollback")
        verify(previous, self.payload(previous))
        atomic_save(folder / "current.json", json.dumps(previous).encode())
        self.installed[key] = previous
        (folder / "previous.json").unlink(missing_ok=True)

    def remove(self, key):
        item = self.installed[key]
        if item == self.builtin.get(key):
            raise ValueError("Bundled extension")
        folder = self.root / key
        if folder.is_symlink() or folder.resolve().parent != self.root.resolve():
            raise ValueError("Invalid directory")
        for name in ("current.json", "previous.json"):
            (folder / name).unlink(missing_ok=True)
        for path in folder.glob("*.json"):
            if re.fullmatch("[0-9a-f]{64}", path.stem):
                path.unlink(missing_ok=True)
        self.installed.pop(key)
        if key in self.builtin:
            self.installed[key] = self.builtin[key]
