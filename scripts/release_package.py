"""Write the ZIP and matching SHA-256 asset for a built portable directory."""

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
import sys
import zipfile


def verify_startup(portable):
    """Catch missing frozen imports before replacing the last release."""
    with tempfile.TemporaryDirectory() as directory:
        screenshot = Path(directory) / "preview.png"
        subprocess.run(
            [str((portable / "INFINILOG.exe").resolve()), "--demo", "--config",
             str(Path(directory) / "settings.json"), "--screenshot", str(screenshot)],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), cwd=directory,
            check=True, timeout=60,
        )
        if not screenshot.is_file() or screenshot.stat().st_size < 1024:
            raise RuntimeError("Portable demo failed to render")


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from app.updates.app_update import VERSION, version_tuple
        version_tuple(VERSION)
        print(VERSION)
        return
    args = sys.argv[1:]
    offline = len(args) == 3 and args[2] == "--offline-can"
    if len(args) != 2 and not offline:
        raise SystemExit("Usage: release_package.py PORTABLE OUTPUT [--offline-can]")
    portable, destination = map(Path, args[:2])
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / ("INFINILOG-offline-can.zip" if offline else "INFINILOG-portable.zip")
    temporary = archive.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as package:
            public_files = (
                portable / "INFINILOG.exe", portable / "README.md", portable / "UPDATE.md", portable / "demo_config.json",
                portable / "docs/ROADMAP.md", portable / "docs/RELEASING.md", portable / "docs/MANUAL.md",
                portable / "docs/images/can-summary.png", portable / "examples/dm_feedback.json",
                portable / "examples/dji_speed.json", portable / "examples/example-percent.ilog",
                portable / "examples/build_meter.py",
            )
            runtime = portable / "_internal"
            if not (runtime / "version.txt").is_file():
                raise FileNotFoundError("Missing build runtime version")
            vendor = tuple(portable / ".local" / "can" / name for name in ("dm_device.dll", "libusb-1.0.dll"))
            if all(file.is_file() for file in vendor):
                for file in vendor:
                    package.write(file, f"INFINILOG/_internal/{file.name}")
            elif offline or any(file.is_file() for file in vendor):
                raise FileNotFoundError("CAN package requires both runtime files")
            managed_names = {file.name for file in vendor if file.is_file()}
            # Widgets uses OS input methods and does not render PDF thumbnails.
            unused = {"qtvirtualkeyboardplugin.dll", "qt6virtualkeyboard.dll",
                      "qt6quick.dll", "qt6qml.dll", "qt6qmlmeta.dll", "qt6qmlmodels.dll",
                      "qt6qmlworkerscript.dll", "qpdf.dll", "qt6pdf.dll"}
            runtime_files = (entry for entry in runtime.rglob("*")
                             if entry.is_file() and entry.name.lower() not in unused and not (entry.parent == runtime and entry.name in managed_names))
            for file in (*public_files, *runtime_files):
                package.write(file, "INFINILOG/" + file.relative_to(portable).as_posix())
        if sys.platform == "win32" and not offline:
            with tempfile.TemporaryDirectory() as scratch, zipfile.ZipFile(temporary) as package:
                package.extractall(scratch)
                verify_startup(Path(scratch) / "INFINILOG")
        with temporary.open("rb") as file:
            checksum = hashlib.file_digest(file, "sha256").hexdigest()
        temporary.replace(archive)
        archive.with_name(archive.name + ".sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
