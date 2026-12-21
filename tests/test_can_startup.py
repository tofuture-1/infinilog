import ctypes as c
from queue import Queue
from unittest import TestCase
from unittest.mock import Mock, patch

from app.can.dm_can_native import DMCan, Frame, Handle
from app.can.session import CanSession


class AdapterStartupTests(TestCase):
    def setUp(self):
        driver = self.driver = DMCan.__new__(DMCan)
        driver.device = driver.context = Handle(1)
        driver.frames = Queue()
        driver.enabled = False
        driver.callback = driver._receive
        self.calls = Mock()
        for name in ("device_get", "device_open", "device_get_channel_baudrate",
                     "device_enable_channel", "device_hook_recv_callback",
                     "device_disable_channel", "device_close"):
            setattr(driver, name, getattr(self.calls, name))

    def test_first_frame_and_order(self):
        f = Frame(identifier=1, flags=128)
        def register(handle, callback):
            callback(handle, c.pointer(f))
            f.identifier = 42
        self.driver.device_hook_recv_callback.side_effect = register
        self.driver.start(0)
        self.assertEqual([call[0] for call in self.calls.mock_calls], [
            "device_get", "device_open", "device_get_channel_baudrate",
            "device_enable_channel", "device_hook_recv_callback"])
        self.assertEqual(self.driver.frames.get_nowait()["id"], 1)

    def test_close_disables_only_our_channel_once(self):
        self.driver.start(0, channel=1)
        self.driver.device_disable_channel.return_value = False
        self.assertFalse(self.driver.close())
        self.driver.close()
        self.assertEqual(self.calls.device_disable_channel.call_args.args[1], 1)
        self.assertEqual([x[0] for x in self.calls.mock_calls[-2:]],
                         ["device_disable_channel", "device_close"])
        self.calls.device_close.assert_called_once()

    @patch("app.can.dm_can_native.time.sleep")
    def test_failed_enable_never_hooks(self, sleep):
        self.driver.device_enable_channel.return_value = False
        with self.assertRaises(OSError):
            self.driver.start(0)
        self.driver.device_hook_recv_callback.assert_not_called()
        self.driver.close()
        self.calls.device_disable_channel.assert_not_called()

    def test_bad_channels_stay_auditable(self):
        session = CanSession()
        session.stream = Mock()
        self.driver.start(0)
        for ch in (0, 36, 76, 248, 0):
            self.driver._receive(None, c.pointer(Frame(channel=ch)))
            session.append(self.driver.frames.get_nowait(), 1000000, 1000000)
        session.publish(dict(total=session.total), None)
        self.assertEqual(session.snapshot[0]["valid_frames"], 2)
        self.assertEqual(session.anomalies, 3)
        self.assertEqual(sum(session.ids.values()), 2)
        self.assertEqual([call.args[0][0]["valid"] for call in session.stream.publish.call_args_list],
                         [True, False, False, False, True])

    def test_classic_and_fd_modes(self):
        self.driver.start(0)
        for enabled, ident, flags, reason in (
            (False, 1, 0x80, None),
            (False, 0x40000001, 0xF5, "fd_on_classic_channel"),
            (True, 0x40000001, 0xF5, None),
            (True, 0xC0000001, 0xF5, "invalid_fd_remote"),
            (True, 1, 0x84, "brs_on_classic_frame"),
            (True, 0x80000001, 0x80, None),
        ):
            self.driver.fd_enabled = enabled
            self.driver._receive(None, c.pointer(Frame(identifier=ident, flags=flags)))
            self.assertEqual(self.driver.frames.get_nowait().get("anomaly"), reason)

    def test_corrupt_startup_burst_preserves_boundaries(self):
        d = self.driver
        d.start(0)
        d._last_callback, d._startup_end = 10., 10.05
        for i in range(6):
            d._check_startup(dict(ts=10+i*.0001, anomaly="unexpected_channel"))
        suspect = dict(ts=10.001)
        d._check_startup(suspect)
        self.assertEqual(suspect["anomaly"], "suspect_startup_burst")
        clean = dict(ts=10.005)
        d._check_startup(clean)
        self.assertNotIn("anomaly", clean)
        d._bad_run = 10
        clean = dict(ts=10.051)
        d._check_startup(clean)
        self.assertNotIn("anomaly", clean)
