from urllib.error import HTTPError
import hashlib
import base64
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from io import BytesIO
from unittest.mock import patch
import zipfile

from app.updates.app_update import cached_package, defer_update, PACKAGE, SUM_NAME, REPO, latest_release, stage_update, version_tuple


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installed = self.root / "existing"
        self.installed.mkdir()
        (self.installed / "infinilog_config.json").write_bytes(b'{"theme":"classic"}')
        (self.installed / "custom_history.npz").write_bytes(b"history")

    def test_retained_rollback_payload(self):
        from app.updates.app_update import retained_versions, prepare_rollback, cleanup_installed
        root = self.installed
        stage = root / ".infinilog-update-abcdefgh"
        old = stage / "previous"
        (old / "_internal").mkdir(parents=True)
        (old / "_internal/version.txt").write_text("1.4.0")
        (old / "INFINILOG.exe").write_bytes(b"MZtest")
        self.assertFalse(retained_versions(root))
        (stage / "retain").write_text("1.4.0")
        self.assertEqual(retained_versions(root), [("1.4.0", old)])
        self.assertFalse(cleanup_installed(root))
        payload, version = prepare_rollback(root, old)
        self.assertEqual(version, "1.4.0")
        self.assertEqual((payload / "payload/INFINILOG.exe").read_bytes(), b"MZtest")
        self.assertTrue((old / "INFINILOG.exe").is_file())
        self.assertEqual((root / "custom_history.npz").read_bytes(), b"history")

    def test_cleanup_only_completed_older_versions(self):
        from app.updates.app_update import cleanup_installed
        root = self.installed
        def install(folder,version):
            (folder / "_internal").mkdir(parents=True)
            (folder / "_internal/version.txt").write_text(version)
            (folder / "INFINILOG.exe").write_bytes(b"app")
        install(root,"1.4.0")
        stages = [root / (".infinilog-update-%08d" % i) for i in range(6)]
        for i,stage in enumerate(stages):
            install(stage / "previous","1.3.8" if i!=3 else "1.4.0")
            (stage / "payload").mkdir()
        (root / "infinilog_update.log").write_text("".join(
            f"time Update installed. Previous files: C:\\app\\{stage.name}\\previous\n" for stage in stages[:-1]))
        (root / ".infinilog-pending").write_text(stages[1].name)
        (stages[2] / "recording.csv").touch()
        (stages[4] / "payload/new.exe").touch()
        self.assertEqual(cleanup_installed(root),[stages[0].name])
        self.assertTrue(all(s.exists() for s in stages[1:]))
        self.assertEqual(cleanup_installed(root),[])
        self.assertEqual((root / "custom_history.npz").read_bytes(),b"history")

    def archive(self, version="1.2.0", unsafe=None):
        archive = self.root / PACKAGE
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("INFINILOG/INFINILOG.exe", b"test fixture")
            package.writestr("INFINILOG/_internal/version.txt", version)
            package.writestr("INFINILOG/_internal/themes/studio.qss", "studio")
            package.writestr("INFINILOG/_internal/themes/classic.qss", "classic")
            package.writestr("INFINILOG/infinilog_config.json", "must not replace")
            if unsafe:
                package.writestr(unsafe, "unsafe")
        (self.root / SUM_NAME).write_text(
            f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {PACKAGE}\n", encoding="ascii"
        )
        return archive

    def test_legacy_release_title(self):
        asset = {"name": PACKAGE, "state": "uploaded", "digest": "sha256:" + "b" * 64,
                 "browser_download_url": f"https://github.com/{REPO}/releases/download/INFINILOG/{PACKAGE}"}
        data = {"tag_name": "INFINILOG", "name": "v1.3.5", "assets": [asset]}
        with patch("app.updates.app_update._request", return_value=BytesIO(json.dumps(data).encode())):
            self.assertEqual(latest_release("1.3.4").version, "v1.3.5")

    def test_rate_limit_uses_public_release_redirect(self):
        for code in (403, 429):
            page = BytesIO()
            page.geturl = lambda: f"https://github.com/{REPO}/releases/tag/v1.3.7"
            error = HTTPError("api", code, "rate limit", {}, None)
            with patch("app.updates.app_update._request", side_effect=[error, page, BytesIO(b"a" * 64)]):
                result = latest_release("1.3.6")
                self.assertEqual(result.version, "v1.3.7")
                self.assertEqual(result.digest, "a" * 64)

    def test_local_staging_keeps_configuration_and_history_out_of_payload(self):
        received = []
        archive = self.archive()
        stage, version = stage_update(self.installed, archive=archive, current="1.1.0", progress=received.append)
        self.assertEqual(received[-1], archive.stat().st_size)
        self.assertEqual(version, "1.2.0")
        self.assertEqual({file.name for file in (stage / "payload").iterdir()}, {"INFINILOG.exe", "_internal"})
        self.assertEqual((self.installed / "infinilog_config.json").read_bytes(), b'{"theme":"classic"}')
        self.assertEqual((self.installed / "custom_history.npz").read_bytes(), b"history")

    def test_cached_archive_is_rechecked_after_restart(self):
        stage, _ = stage_update(self.installed, archive=self.archive(), current="1.1.0")
        defer_update(stage)
        archive = cached_package(self.installed)
        self.assertEqual(archive, stage / "package.zip")
        _, version = stage_update(self.installed, archive=archive, current="1.1.0")
        self.assertEqual(version, "1.2.0")
        archive.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            stage_update(self.installed, archive=archive, current="1.1.0")

    def test_bad_hash_version_and_zip_paths_leave_no_stage(self):
        archive = self.archive()
        (self.root / SUM_NAME).write_text("0" * 64, encoding="ascii")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            stage_update(self.installed, archive=archive, current="1.1.0")
        with self.assertRaisesRegex(ValueError, "newer"):
            stage_update(self.installed, archive=self.archive(), current="1.2.0")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            stage_update(self.installed, archive=self.archive(unsafe="INFINILOG/_internal/../bad"), current="1.1.0")
        self.assertFalse(list(self.installed.glob(".infinilog-update-*")))

    def test_uses_matching_assets_from_a_newer_stable_release(self):
        self.assertGreater(version_tuple("V1.10.0"), version_tuple("1.2.0"))
        asset_url = f"https://github.com/{REPO}/releases/download/v1.2.0/"
        release = {"tag_name": "v1.2.0", "assets": [{
            "name": PACKAGE, "state": "uploaded", "browser_download_url": asset_url + PACKAGE,
            "digest": "sha256:" + "b" * 64,
        }]}
        with patch("app.updates.app_update._request", return_value=BytesIO(json.dumps(release).encode())):
            update = latest_release("1.1.0")
            self.assertEqual(update.version, "v1.2.0")
            self.assertEqual(update.digest, "b" * 64)
        with patch("app.updates.app_update._request", return_value=BytesIO(json.dumps(release).encode())):
            self.assertIsNone(latest_release("1.2.0"))

    def test_uses_separate_checksum_if_host_has_no_digest(self):
        base = f"https://github.com/{REPO}/releases/download/v1.2.0/"
        release = {"tag_name": "v1.2.0", "assets": [
            {"name": name, "state": "uploaded", "browser_download_url": base + name}
            for name in (PACKAGE, SUM_NAME)
        ]}
        with patch("app.updates.app_update._request", side_effect=[
            BytesIO(json.dumps(release).encode()), BytesIO(("a" * 64 + "  " + PACKAGE).encode()),
        ]):
            self.assertEqual(latest_release("1.1.0").digest, "a" * 64)

    @unittest.skipUnless(sys.platform == "win32", "Windows installer")
    def test_installer_preserves_user_files_and_rolls_back_failed_start(self):
        implementation = (Path(__file__).resolve().parents[1] / "scripts" / "apply_update.ps1").read_text(encoding="utf-8")
        # Exercise the real file transaction without opening an application or a message box.
        implementation = "\n".join(line for line in implementation.splitlines() if
                                   "Windows.Forms" not in line)
        for fail in (False, True):
            with self.subTest(fail=fail):
                runtime = self.installed / "_internal"
                runtime.mkdir(exist_ok=True)
                (runtime / "version.txt").write_text("1.1.0", encoding="ascii")
                exe = self.installed / "INFINILOG.exe"
                exe.write_bytes(b"old program")
                stage, _ = stage_update(self.installed, archive=self.archive(), current="1.1.0")
                env = dict(
                    os.environ,
                    INFINILOG_UPDATE_ROOT=str(self.installed),
                    INFINILOG_UPDATE_STAGE=str(stage),
                    INFINILOG_UPDATE_PID="2147483647",
                    INFINILOG_UPDATE_VERSION="1.1.0",
                    INFINILOG_UPDATE_CONFIG=str(self.installed / "infinilog_config.json"),
                )
                mock_start = "throw 'Simulated launch failure'" if fail else "return"
                script = f"function Start-Process {{ {mock_start} }}\n" + implementation
                encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    env=env, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(result.returncode, int(fail), result.stderr)
                self.assertEqual(exe.read_bytes(), b"old program" if fail else b"test fixture")
                self.assertEqual((runtime / "version.txt").read_text(), "1.1.0" if fail else "1.2.0")
                self.assertEqual((self.installed / "infinilog_config.json").read_bytes(), b'{"theme":"classic"}')
                self.assertEqual((self.installed / "custom_history.npz").read_bytes(), b"history")
