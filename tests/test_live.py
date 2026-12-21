import random
import threading
import unittest
from unittest.mock import patch

import numpy as np

from app.core import native_capture
from app.core.acquisition import JustFloatParser, FireWaterParser, JF_TAIL
from app.core.data_bus import LiveStream


class LiveTests(unittest.TestCase):
    def test_independent_cursors_and_clear(self):
        log = LiveStream(3)
        log.publish([1, 2, 3])
        fast = log.read(0, 2)
        log.publish([4, 5])
        self.assertEqual(log.read(fast["cursor"])["items"], [3, 4, 5])
        self.assertEqual(log.read(0)["missed"], 2)
        log.clear()
        log.publish([6])
        self.assertEqual(log.read(1)["items"], [6])
        self.assertEqual(log.read(1)["missed"], 4)
        with self.assertRaises(ValueError):
            log.read(7)

    def test_short_read_has_no_batch_delay(self):
        parser = FireWaterParser()
        with patch.object(native_capture, "firewater", side_effect=AssertionError):
            for i in range(1, 5):
                self.assertEqual(len(parser.feed(b"1,2,3\n" * i)), i)
                self.assertFalse(parser.buf)

    def test_waiter(self):
        log = LiveStream(16)
        timer = threading.Timer(.02, lambda: log.publish(["sample"]))
        timer.start()
        self.assertEqual(log.read(0, timeout=.5)["items"], ["sample"])
        timer.join()

    @unittest.skipUnless(native_capture.LIB, "Build native DLL first")
    def test_native_matches_reference(self):
        noise = b"\x00" + JF_TAIL + np.array([np.nan, 1e18], "<f4").tobytes() + JF_TAIL
        jf = b"".join(np.arange(n, dtype="<f4").tobytes()+JF_TAIL
                      for n in [2, 4, 4, 4, 32, 32, 33, 8, 8])
        fw = b"foo:-3.25, 1.2e6;5\t-0\r\n\n1,2,3\n4.5,6.1\n" * 10
        for parser, raw in [(JustFloatParser, (jf + noise)*40 + jf[:3]),
                            (FireWaterParser, (fw + b"empty:,bad,1_000,10\nNaN,-inf\n")*10+b"partial")]:
            a, b, rng = parser(), parser(), random.Random(135)
            while raw:
                n = rng.randrange(1, 92)
                part, raw = raw[:n], raw[n:]
                actual = a.feed(part)
                with patch.object(native_capture, "LIB", None):
                    expected = b.feed(part)
                self.assertEqual(len(actual), len(expected))
                for x, y in zip(actual, expected):
                    np.testing.assert_array_equal(x, y)
                self.assertEqual((a.frames, a.channels, a.resyncs, a.buf),
                                 (b.frames, b.channels, b.resyncs, b.buf))
            self.assertGreater(a.native_batches, 0)
