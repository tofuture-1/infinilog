#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bootstrap_deps.py — 直接下载 wheel 并解压到 .deps

为什么不用 pip：
  当前工程路径包含中文，Windows 下 pip 的临时目录编码会出错
  （Permission denied: ...\\<乱码>\\.piptmp\\pip-unpack-...）。
  这个脚本用 Python 自己下载/解压，完全绕开 pip 的临时目录。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
DEPS = HERE / ".deps"
WHEELS = HERE / ".wheels"

PACKAGES = [
    ("PySide6-Essentials", "6.12.1"),
    ("shiboken6", "6.12.1"),
    ("pyqtgraph", "0.14.0"),
    ("numpy", "2.5.5"),
    ("pyserial", "3.5"),
    ("colorama", "0.4.6"),
]


def wheel_rank(filename: str) -> int:
    name = filename.lower()
    if "cp313" in name and "win_amd64" in name:
        return 0
    if "abi3" in name and "win_amd64" in name:
        return 1
    if "py3-none-any" in name or "py2.py3-none-any" in name:
        return 2
    return 99


def pick_wheel(files: list[dict]) -> dict:
    candidates = [f for f in files if f["filename"].endswith(".whl") and wheel_rank(f["filename"]) < 99]
    if not candidates:
        raise RuntimeError("no compatible wheel")
    candidates.sort(key=lambda f: (wheel_rank(f["filename"]), f["filename"]))
    return candidates[0]


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"  cached {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
        return
    print(f"  downloading {dest.name}")
    with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 / total
                print(f"\r  {done / 1e6:6.1f} / {total / 1e6:6.1f} MB ({pct:5.1f}%)", end="")
            else:
                print(f"\r  {done / 1e6:6.1f} MB", end="")
        print()


def main() -> int:
    DEPS.mkdir(exist_ok=True)
    WHEELS.mkdir(exist_ok=True)
    print(f"workspace: {HERE}")
    print(f"target   : {DEPS}")
    for pkg, version in PACKAGES:
        print(f"[{pkg} {version}]")
        meta_url = f"https://pypi.org/pypi/{pkg}/{version}/json"
        with urllib.request.urlopen(meta_url, timeout=60) as r:
            meta = json.load(r)
        wheel = pick_wheel(meta["urls"])
        print(f"  selected: {wheel['filename']}")
        dest = WHEELS / wheel["filename"]
        download(wheel["url"], dest)
        with zipfile.ZipFile(dest) as zf:
            zf.extractall(DEPS)
        print(f"  extracted -> {DEPS}")

    # 验证
    sys.path.insert(0, str(DEPS))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import numpy
    import serial
    import pyqtgraph
    import PySide6
    print("\nOK:")
    print("  numpy     ", numpy.__version__)
    print("  pyserial  ", serial.__version__)
    print("  pyqtgraph ", pyqtgraph.__version__)
    print("  PySide6   ", PySide6.__version__)
    print("\n运行： python infinilog.py --demo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
