"""Write the ZIP and matching SHA-256 asset for a built portable directory."""

import hashlib
from pathlib import Path
import sys
import zipfile


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from app_update import VERSION, version_tuple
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
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as package:
            public_files = (
                portable / "INFINILOG.exe", portable / "README.md", portable / "demo_config.json",
                portable / "docs/RELEASING.md",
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
            runtime_files = (entry for entry in runtime.rglob("*")
                             if entry.is_file() and not (entry.parent == runtime and entry.name in managed_names))
            for file in (*public_files, *runtime_files):
                package.write(file, "INFINILOG/" + file.relative_to(portable).as_posix())
        with temporary.open("rb") as file:
            checksum = hashlib.file_digest(file, "sha256").hexdigest()
        temporary.replace(archive)
        archive.with_name(archive.name + ".sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
