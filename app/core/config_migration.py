"""Versioned project settings and lossless migration of supported profiles."""
import copy
import json
import math
import os
from pathlib import Path
import tempfile


from app.ui.card_layout import check_ids, check_workspace

SCHEMA_VERSION = 3
MAX_CONFIG_BYTES = 4 * 1024 * 1024


def migrate(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a settings object")
    version = data.get("version", 1)
    if type(version) is not int or not 1 <= version <= SCHEMA_VERSION:
        raise ValueError(f"Unsupported settings version: {version}")
    if data.get("type") in ("channels", "workspaces"):
        raise ValueError("Use the channel or workspace template menu for this file")
    settings = copy.deepcopy(data)
    for key in ("panels", "workspaces", "channel_names", "channel_colors", "visible", "markers", "commands"):
        if key in settings and not isinstance(settings[key], list):
            raise ValueError(f"Expected a list for {key}")
    if version == 1:
        for old, new in (("baudrate", "baud"), ("bytesize", "data_bits"), ("stopbits", "stop_bits")):
            if new not in settings and old in settings:
                settings[new] = settings[old]
        for group in (settings.get("panels", []), *(ws.get("panels", []) for ws in settings.get("workspaces", [])
                                                    if isinstance(ws, dict))):
            if not isinstance(group, list):
                continue
            for panel in group:
                if not isinstance(panel, dict):
                    continue
                channels = panel.get("channels", [])
                if not isinstance(channels, list):
                    continue
                channels = sorted({int(i) for i in channels if (type(i) is int or isinstance(i, str) and i.isdecimal())
                                   and 0 <= int(i) < 32})
                panel["channels"] = channels
                mode = panel.get("view_mode")
                panel.setdefault("line_channels", [] if mode == "bar" else channels[:])
                panel.setdefault("bar_channels", [] if mode in ("line", None) else channels[:])
    for key in ("data_bits", "stop_bits"):
        if isinstance(settings.get(key), str):
            value = float(settings[key])
            if not math.isfinite(value):
                raise ValueError(f"Invalid {key}")
            settings[key] = int(value) if value.is_integer() else value
    check_ids(settings.get("workspaces", []))
    if not settings.get("workspaces"):
        check_workspace({"panels":settings.get("panels",[])})
    for ws in settings.get("workspaces", []):
        check_workspace(ws)
    settings["version"] = SCHEMA_VERSION
    return settings


def read_settings(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        content = stream.read(MAX_CONFIG_BYTES + 1)
    if len(content) > MAX_CONFIG_BYTES:
        raise ValueError("Settings file is too large")
    raw = json.loads(content)
    return migrate(raw), raw.get("version", 1)


def write_settings(path, data):
    path = Path(path)
    file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                       prefix=f".{path.name}.", suffix=".tmp", delete=False)
    temporary = Path(file.name)
    try:
        with file:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
