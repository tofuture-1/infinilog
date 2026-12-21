import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import app.core.plot_sampling as sampling
from app.can.can_signals import decode, load_decoder


class CoreTests(unittest.TestCase):
    def test_byte_order_and_bounds(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"test.json"
            field = dict(id=1, start=0, bits=16, name="speed", signed=True, endian="little", scale=.5)
            p.write_text(json.dumps(dict(version=1, signals=[field])))
            row = dict(id=1, data="FE FF", extended=False, remote=False)
            self.assertEqual(decode(row, load_decoder(p))[0]["value"], -1)
            self.assertEqual(decode(dict(row,data="FE"), load_decoder(p)), [])
            for key, value in (("bits", 33), ("start", 511), ("id", 2048), ("endian","bad")):
                p.write_text(json.dumps(dict(version=1, signals=[dict(field, **{key:value})])))
                with self.assertRaises(ValueError):
                    load_decoder(p)

    def test_rust_equivalence(self):
        if not sampling._native:
            self.skipTest("Run scripts/build_core.bat first")
        rng = np.random.default_rng(20)
        for n in (243, 1024, 4097, 30000):
            ts = np.arange(n, dtype=float)
            data = rng.integers(-4,5,(8,n)).astype(np.float32)
            for array in (data, data[:,::-1], np.where(data==0,np.nan,data)):
                with patch.object(sampling,"_native",None):
                    expected = sampling.peak_samples(ts,array,204)
                actual = sampling.peak_samples(ts,array,204)
                for x,y in zip(actual,expected):
                    np.testing.assert_array_equal(x,y)
