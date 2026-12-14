import tempfile
import unittest
from pathlib import Path

from infinilog import CsvExport, recover_recordings


class RecoveryTests(unittest.TestCase):
    def test_recover_only_complete_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            part = root / "infinilog-test.csv.part"
            part.write_bytes(b"\xef\xbb\xbftime_s,a\r\n0,1\r\n1,")
            (root / "test.pending").write_text(str(part), encoding="utf8")
            result = recover_recordings(root)
            self.assertEqual(result[0].read_bytes(), part.read_bytes()[:-2])
            self.assertFalse(recover_recordings(root))

    def test_success_clears_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = CsvExport(root / "ok.csv", ("a",), recovery_dir=root)
            job.append(1, [2])
            job.finish()
            job.run()
            self.assertFalse(job.error, job.error)
            self.assertEqual(job.rows, 1)
            self.assertFalse(list(root.glob("*.pending")))
