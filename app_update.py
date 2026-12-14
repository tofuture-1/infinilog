"""Versioned portable releases and verified staging, independent of Qt."""

import base64
from dataclasses import dataclass
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile


REPO = "tofuture-1/infinilog"
PACKAGE = "INFINILOG-portable.zip"
SUM_NAME = PACKAGE + ".sha256"
EXE = "INFINILOG.exe"
LIMIT = 1024**3
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
VERSION = (RESOURCES / "version.txt").read_text(encoding="ascii").strip()


def version_tuple(value):
    match = re.fullmatch(r"[vV]?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value)
    if not match:
        raise ValueError(f"Invalid stable version: {value!r}")
    return tuple(map(int, match.groups()))


@dataclass(frozen=True)
class Release:
    version: str
    archive: str
    digest: str
    notes: str = ""


def _request(url):
    return urlopen(Request(url, headers={"User-Agent": f"INFINILOG/{VERSION}"}), timeout=20)


def latest_from_page(current):
    # GitHub's public release redirect does not consume the REST API quota.
    base = f"https://github.com/{REPO}/releases"
    with _request(base + "/latest") as page:
        url = urlparse(page.geturl())
        if url.path == f"/{REPO}/releases/tag/INFINILOG":
            title = re.search(rb"<title>Release ([vV]?\d+\.\d+\.\d+) ", page.read(524288))
            if not title:
                raise ValueError("Missing stable release title")
    if url.scheme != "https" or url.netloc != "github.com":
        raise ValueError("Unexpected release host")
    if url.path.rstrip("/") == f"/{REPO}/releases":
        return None
    prefix = f"/{REPO}/releases/tag/"
    if not url.path.startswith(prefix):
        raise ValueError("Unexpected release redirect")
    tag = url.path[len(prefix):]
    version = title[1].decode("ascii") if tag == "INFINILOG" else tag
    if version_tuple(version) <= version_tuple(current):
        return None
    assets = f"{base}/download/{tag}/"
    with _request(assets + SUM_NAME) as response:
        digest = _digest(response.read(1024).decode("ascii"))
    return Release(version, assets + PACKAGE, digest)


def latest_release(current=VERSION):
    try:
        with _request(f"https://api.github.com/repos/{REPO}/releases/latest") as response:
            release = json.loads(response.read(1024 * 1024))
    except HTTPError as exc:
        if exc.code in (403, 429):
            return latest_from_page(current)
        if exc.code == 404:
            return None
        raise
    tag = release["tag_name"]
    version = release.get("name", "").strip() if tag == "INFINILOG" else tag
    if release.get("draft") or release.get("prerelease") or version_tuple(version) <= version_tuple(current):
        return None
    assets = {asset["name"]: asset for asset in release["assets"] if asset.get("state") == "uploaded"}

    def asset_url(name):
        if name not in assets:
            raise ValueError(f"Release {version} is missing {name}")
        url = urlparse(assets[name]["browser_download_url"])
        if (url.scheme, url.netloc, url.path) != (
            "https", "github.com", f"/{REPO}/releases/download/{tag}/{name}"
        ):
            raise ValueError("Unexpected release download URL")
        return url.geturl()

    archive = asset_url(PACKAGE)
    published_digest = assets[PACKAGE].get("digest") or ""
    if not published_digest.startswith("sha256:"):
        if SUM_NAME not in assets:
            raise ValueError(f"Release {version} has no SHA-256 digest")
        with _request(asset_url(SUM_NAME)) as response:
            published_digest = "sha256:" + response.read(1024).decode("ascii")
    return Release(version, archive, _digest(published_digest.removeprefix("sha256:")), str(release.get("body") or "")[:3000])


def _digest(text):
    match = re.fullmatch(r"([a-fA-F0-9]{64})(?:\s+\*?INFINILOG-portable\.zip)?\s*", text)
    if not match:
        raise ValueError("Invalid SHA-256 file")
    return match[1].lower()


def stage_update(installation, *, release=None, archive=None, current=VERSION, progress=None):
    """Return a verified staging directory on the same volume as the installation."""
    if (release is None) == (archive is None):
        raise ValueError("Select exactly one update source")
    stage = Path(tempfile.mkdtemp(prefix=".infinilog-update-", dir=installation))
    try:
        bundle = stage / "package.zip"
        if release:
            expected = release.digest
            source = _request(release.archive)
        else:
            archive = Path(archive)
            with archive.with_name(archive.name + ".sha256").open(encoding="ascii") as checksum:
                expected = _digest(checksum.read(1024))
            source = archive.open("rb")
        digest = hashlib.sha256()
        total = 0
        with source, bundle.open("wb") as target:
            while block := source.read(1024 * 1024):
                total += len(block)
                if total > LIMIT:
                    raise ValueError("Update archive is too large")
                digest.update(block)
                target.write(block)
                if progress:
                    progress(total)
        if digest.hexdigest() != expected:
            raise ValueError("Update SHA-256 does not match")

        payload = stage / "payload"
        _extract(bundle, payload)
        version = (payload / "_internal" / "version.txt").read_text(encoding="ascii").strip()
        if version_tuple(version) <= version_tuple(current):
            raise ValueError("Select a version newer than the installed version")
        if release and version_tuple(version) != version_tuple(release.version):
            raise ValueError("Release tag and package version differ")
        # Keep the verified archive for a deferred restart. Re-extract on resume.
        (stage / "package.zip.sha256").write_text(expected, encoding="ascii")
        return stage, version
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def cached_package(root):
    root = Path(root)
    marker = root / ".infinilog-pending"
    try:
        name = marker.read_text(encoding="ascii")
        if not re.fullmatch(r"\.infinilog-update-[a-z0-9_]{8}", name):
            return None
        stage = root / name
        archive = stage / "package.zip"
        if stage.resolve().parent != root.resolve() or stage.is_symlink() or stage.is_junction():
            return None
        if archive.is_file() and not archive.is_symlink():
            return archive
    except (OSError, ValueError):
        pass
    return None


def defer_update(stage):
    marker = stage.parent / ".infinilog-pending"
    temporary = stage / "pending.tmp"
    temporary.write_text(stage.name, encoding="ascii")
    temporary.replace(marker)


def _extract(bundle, payload):
    seen = set()
    total = 0
    with zipfile.ZipFile(bundle) as package:
        for member in package.infolist():
            name = member.filename.rstrip("/")
            parts = name.split("/")
            if parts[0] != "INFINILOG" or any(
                not part or part in (".", "..") or part[-1] in ". "
                or any(char in '\\:*?"<>|' or ord(char) < 32 for char in part)
                or ntpath.isreserved(part)
                for part in parts
            ):
                raise ValueError("Unsafe update archive path")
            mode = stat.S_IFMT(member.external_attr >> 16)
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("Unsupported update archive entry")
            key = name.casefold()
            if key in seen:
                raise ValueError("Duplicate update archive path")
            seen.add(key)
            if len(parts) < 2 or parts[1] not in (EXE, "_internal") or member.is_dir():
                continue
            if parts[1] == EXE and len(parts) != 2:
                raise ValueError("Invalid executable path")
            total += member.file_size
            if total > 2 * LIMIT:
                raise ValueError("Unpacked update is too large")
            target = payload.joinpath(*parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(member) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)
    if not all((payload / name).is_file() for name in (
        EXE, "_internal/version.txt", "_internal/themes/studio.qss", "_internal/themes/classic.qss"
    )):
        raise ValueError("Update does not contain a complete portable build")


def launch_installer(installation, stage, config_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith("_PYI_")}
    env.update(
        INFINILOG_UPDATE_ROOT=str(installation),
        INFINILOG_UPDATE_STAGE=str(stage),
        INFINILOG_UPDATE_PID=str(os.getpid()),
        INFINILOG_UPDATE_VERSION=VERSION,
        INFINILOG_UPDATE_CONFIG=str(Path(config_path).resolve()),
        PYINSTALLER_RESET_ENVIRONMENT="1",
    )
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (RESOURCES / "apply_update.ps1").read_text(encoding="utf-8") if getattr(sys, "frozen", False) else (
        RESOURCES / "scripts/apply_update.ps1"
    ).read_text(encoding="utf-8")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    import ctypes
    set_dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
    set_dll_directory.argtypes = [ctypes.c_wchar_p]
    set_dll_directory(None)
    try:
        subprocess.Popen(
            [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            cwd=stage, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    finally:
        if getattr(sys, "frozen", False):
            set_dll_directory(str(RESOURCES))
