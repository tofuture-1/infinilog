"""Project interchange uses data files only. Never overwrite an existing project."""
from pathlib import Path
import os
import re
import shutil
import tempfile
import zipfile

from app.core.config_migration import MAX_CONFIG_BYTES, read_settings


def allowed(name):
    return name in ("project.json", "project_history.npz") or bool(re.fullmatch(
        r"\.extensions/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}/(?:current|[a-f0-9]{64})\.json", name))


def pack(path, dest, history=None):
    path, dest = Path(path), Path(dest)
    read_settings(path)
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
        temp = Path(f.name)
    try:
        with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED,compresslevel=2) as z:
            z.write(path, "project.json")
            if history and Path(history).is_file():
                z.write(history, "project_history.npz")
            for entry in (path.parent/".extensions").glob("*/*.json"):
                name = entry.relative_to(path.parent).as_posix()
                if allowed(name) and entry.resolve().is_relative_to(path.parent.resolve()):
                    z.write(entry,name)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def unpack(source, root, name):
    if not name or name in (".","..") or Path(name).name != name or any(c in name for c in ":/\\"):
        raise ValueError("Invalid name")
    with tempfile.TemporaryDirectory(dir=root) as d:
        folder = Path(d)/"content"
        folder.mkdir()
        with zipfile.ZipFile(source) as z:
            entries = z.infolist()
            if len(entries)>512 or sum(e.file_size for e in entries)>512*1024**2:
                raise ValueError("Project too large")
            for e in entries:
                if not allowed(e.filename) or (e.filename.endswith(".json") and e.file_size > MAX_CONFIG_BYTES):
                    raise ValueError("Unsupported project entry")
                target = folder / e.filename
                if hasattr(os.path,"isreserved") and any(os.path.isreserved(part) for part in Path(e.filename).parts):
                    raise ValueError("Invalid file name")
                target.parent.mkdir(parents=True,exist_ok=True)
                with z.open(e) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src,dst)
        read_settings(folder/"project.json")
        history = folder/"project_history.npz"
        if history.exists():
            with zipfile.ZipFile(history) as z:
                if sum(e.file_size for e in z.infolist())>512*1024**2:
                    raise ValueError("History too large")
        (folder/"project.name").write_text(name, "utf8")
        dest = root / name
        if dest.exists():
            raise ValueError("Project directory exists")
        folder.rename(dest)
        return dest/"project.json"
