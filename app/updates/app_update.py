"""Versioned portable releases and verified staging, independent of Qt."""

import base64
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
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
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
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
    alternatives: tuple = ()
    source: str = "GitHub"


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
        if hasattr(response,"geturl"):
            check_host(response.geturl(),"github")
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
    except (OSError, HTTPException, ValueError):
        return latest_from_page(current)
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
            if hasattr(response,"geturl"):
                check_host(response.geturl(),"github")
            published_digest = "sha256:" + response.read(1024).decode("ascii")
    return Release(version, archive, _digest(published_digest.removeprefix("sha256:")), str(release.get("body") or "")[:3000])


GITEE = "https://gitee.com/ChaosAndAbyss/infinilog-chaos/releases"


def latest_gitee(current=VERSION):
    with _request(GITEE + "/latest") as page:
        final = page.geturl()
    tag = final.rsplit("/", 1)[-1]
    if final != GITEE + "/tag/" + tag:
        raise ValueError("Unexpected Gitee redirect")
    if version_tuple(tag) <= version_tuple(current):
        return None
    base = GITEE + "/download/" + tag + "/"
    with _request(base + SUM_NAME) as response:
        check_host(response.geturl(), "gitee")
        digest = _digest(response.read(1024).decode("ascii"))
    return Release(tag, base + PACKAGE, digest, source="Gitee")


def find_update(source="auto", current=VERSION):
    """Manual sources are independent. Auto compares only verified candidates."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from dataclasses import replace

    if source == "github":
        return latest_release(current)
    if source == "gitee":
        return latest_gitee(current)
    if source != "auto":
        raise ValueError("Unknown update source")
    pool = ThreadPoolExecutor(max_workers=2)
    tasks = {pool.submit(latest_release, current): "GitHub",
             pool.submit(latest_gitee, current): "Gitee"}
    candidates, failures = [], []
    try:
        try:
            for task in as_completed(tuple(tasks), timeout=25):
                name = tasks.pop(task)
                try:
                    release = task.result()
                    if release is not None:
                        candidates.append(release)
                except (OSError, ValueError, HTTPException, KeyError, TypeError, EOFError) as exc:
                    failures.append(f"{name}: {exc}")
        except TimeoutError:
            failures.extend(f"{name}: timeout" for name in tasks.values())
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if not candidates:
        if failures:
            raise ValueError(" / ".join(failures))
        return None
    candidates.sort(key=lambda item: version_tuple(item.version), reverse=True)
    best = candidates[0]
    if len(candidates) == 1 or version_tuple(best.version) != version_tuple(candidates[1].version):
        return best
    other = candidates[1]
    if best.digest != other.digest:
        raise ValueError(f"{best.version} GitHub / Gitee SHA-256 不一致，已停止更新 (checksum mismatch)")
    return replace(best, notes=best.notes or other.notes, alternatives=(other.archive,))


def check_host(address, provider):
    url = urlparse(address)
    hosts = {"gitee": ("gitee.com", "foruda.gitee.com"),
             "github": ("github.com", "release-assets.githubusercontent.com",
                        "objects.githubusercontent.com", "github-releases.githubusercontent.com")}
    if url.scheme != "https" or url.netloc not in hosts[provider]:
        raise ValueError("Unexpected download host")


def _digest(text):
    match = re.fullmatch(r"([a-fA-F0-9]{64})(?:\s+\*?INFINILOG-portable\.zip)?\s*", text)
    if not match:
        raise ValueError("Invalid SHA-256 file")
    return match[1].lower()


def stage_update(installation, *, release=None, archive=None, current=VERSION, progress=None, phase=None):
    """Return a verified staging directory on the same volume as the installation."""
    if (release is None) == (archive is None):
        raise ValueError("Select exactly one update source")
    stage = Path(tempfile.mkdtemp(prefix=".infinilog-update-", dir=installation))
    try:
        bundle = stage / "package.zip"
        if release:
            expected = release.digest
            addresses = (release.archive, *release.alternatives)
        else:
            archive = Path(archive)
            with archive.with_name(archive.name + ".sha256").open(encoding="ascii") as checksum:
                expected = _digest(checksum.read(1024))
            addresses = (None,)
        for index, address in enumerate(addresses):
            try:
                digest = hashlib.sha256()
                total = 0
                with (_request(address) if address else archive.open("rb")) as source, bundle.open("wb") as target:
                    if address and hasattr(source, "geturl"):
                        check_host(source.geturl(), "gitee" if address.startswith(GITEE + "/") else "github")
                    if phase:
                        length = getattr(source, "headers", {}).get("Content-Length", "") if address else archive.stat().st_size
                        phase("read", int(length) if str(length).isdigit() and int(length)<=LIMIT else 0)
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
                break
            except (OSError, ValueError, EOFError, HTTPException):
                if index + 1 == len(addresses):
                    raise
                if progress:
                    progress(0)

        if phase:
            phase("extract", 0)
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
    except (OSError, ValueError, HTTPException):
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


def retained_versions(root, current=VERSION):
    root = Path(root).resolve()
    versions = []
    for marker in root.glob(".infinilog-update-*/retain"):
        stage = marker.parent
        if not re.fullmatch(r"\.infinilog-update-[a-z0-9_]{8}", stage.name):
            continue
        old = stage / "previous"
        try:
            if any(p.is_symlink() or p.is_junction() for p in
                   (stage, marker, old, old / EXE, old / "_internal", old / "_internal/version.txt")):
                continue
            version = (old / "_internal/version.txt").read_text("ascii").strip()
            if (marker.read_text("ascii") == version and (old / EXE).is_file()
                    and version_tuple(version) < version_tuple(current)):
                versions.append((version, old))
        except (OSError, ValueError):
            continue
    return sorted(versions, key=lambda entry: version_tuple(entry[0]), reverse=True)


def prepare_rollback(root, old):
    if not any(path == old for _, path in retained_versions(root)):
        raise ValueError("Invalid rollback source")
    if any(p.is_symlink() or p.is_junction() for p in old.rglob("*")):
        raise ValueError("Linked rollback files are not supported")
    stage = Path(tempfile.mkdtemp(dir=root, prefix=".infinilog-update-"))
    try:
        payload = stage / "payload"
        payload.mkdir()
        shutil.copy2(old / EXE, payload / EXE)
        shutil.copytree(old / "_internal", payload / "_internal")
        return stage, (payload / "_internal/version.txt").read_text("ascii").strip()
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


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


def cleanup_installed(root):
    """Remove only obsolete runtimes from logged successful swaps after startup."""
    removed = []
    try:
        root = Path(root).resolve(strict=True)
        current = version_tuple((root / "_internal/version.txt").read_text("ascii").strip())
        if not (root / EXE).is_file():
            return removed
        # Windows PowerShell may have encoded the parent path using the local codepage.
        lines = (root / "infinilog_update.log").read_bytes().splitlines()
        marker = root / ".infinilog-pending"
        pending = marker.read_text("ascii").strip() if marker.exists() else ""
        for stage in root.glob(".infinilog-update-*"):
            try:
                if stage.name == pending or not re.fullmatch(r"\.infinilog-update-[a-z0-9_]{8}", stage.name):
                    continue
                suffix = b"\\" + stage.name.encode("ascii") + b"\\previous"
                if not any(b" Update installed. Previous files: " in line and line.endswith(suffix) for line in lines):
                    continue
                def linked(path):
                    return path.is_symlink() or path.is_junction()
                if linked(stage) or stage.resolve().parent != root:
                    continue
                old = stage / "previous"
                runtime = old / "_internal"
                if any(linked(path) for path in (old,runtime,old / EXE)):
                    continue
                if {x.name for x in stage.iterdir()} - {"previous","payload","package.zip","package.zip.sha256"}:
                    continue
                if {x.name for x in old.iterdir()} != {EXE,"_internal"} or not (old / EXE).is_file():
                    continue
                payload = stage / "payload"
                if linked(payload) or (payload.exists() and any(payload.iterdir())):
                    continue
                if any(linked(path) for path in stage.rglob("*")):
                    continue
                if version_tuple((runtime / "version.txt").read_text("ascii").strip()) >= current:
                    continue
                shutil.rmtree(stage)
                removed.append(stage.name)
            except (OSError, ValueError):
                continue
    except (OSError, ValueError):
        pass
    return removed
