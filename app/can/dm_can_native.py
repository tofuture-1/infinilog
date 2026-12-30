"""Windows adapter for the public DM Device SDK v1.1 C ABI."""
import ctypes as c
import json
import os
import sys
import threading
from pathlib import Path
from queue import Empty, Full, Queue
import time


DLC_LENGTHS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)


class Frame(c.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [("identifier", c.c_uint32), ("timestamp", c.c_uint64),
                ("channel", c.c_uint8), ("flags", c.c_uint8), ("reserved", c.c_uint16),
                ("payload", c.c_uint8 * 64)]


class Bitrate(c.Structure):
    _pack_ = 1
    _fields_ = [("channel", c.c_uint8), ("fd", c.c_bool), ("nominal", c.c_uint32),
                ("data", c.c_uint32), ("nominal_sp", c.c_float), ("data_sp", c.c_float)]


Handle = c.c_void_p
Callback = c.CFUNCTYPE(None, Handle, c.POINTER(Frame))


def decode_frame(frame):
    flags, identifier = frame.flags, frame.identifier
    fd, remote, dlc = bool(flags & 1), bool(identifier >> 31), flags >> 4
    size = 0 if remote else (DLC_LENGTHS[dlc] if fd else min(8, dlc))
    return dict(ts=time.monotonic(), device_ts=frame.timestamp, id=identifier & 0x1FFFFFFF,
                channel=frame.channel, fd=fd, extended=bool(identifier & (1 << 30)),
                remote=remote, direction=bool(flags & 2), brs=bool(flags & 4),
                dlc=dlc, data=bytes(frame.payload[:size]).hex(" ").upper())


class DMCan:
    def __init__(self, path):
        self.dll = None
        self.context, self.device = Handle(), Handle()
        self.frames = Queue(maxsize=8192)
        self.dropped = 0
        self.channel = 0
        self.enabled = False
        self.callback = Callback(self._receive)
        self.dll = c.CDLL(str(Path(path).resolve()), winmode=0x1100)
        for name, args, result in (
            ("context_create", [c.POINTER(Handle)], None),
            ("find_devices", [Handle], c.c_int), ("device_get", [Handle, c.POINTER(Handle), c.c_int], c.c_bool),
            ("device_open", [Handle], c.c_bool), ("device_close", [Handle], None),
            ("device_enable_channel", [Handle, c.c_uint8], c.c_bool),
            ("device_disable_channel", [Handle, c.c_uint8], c.c_bool),
            ("device_get_channel_baudrate", [Handle, c.c_uint8, c.POINTER(Bitrate)], c.c_bool),
            ("device_set_channel_baudrate", [Handle, c.c_uint8, Bitrate], c.c_bool),
            ("device_hook_recv_callback", [Handle, Callback], None),
        ):
            method = getattr(self.dll, f"dmcan_{name}")
            method.argtypes, method.restype = args, result
            setattr(self, name, method)
        self.context_create(c.byref(self.context))
        if not self.context:
            raise OSError("Could not initialize DM Device SDK")

    def _receive(self, _, frame):
        if frame:
            try:
                # The SDK owns this buffer. Read all fields from one local copy.
                row = decode_frame(Frame.from_buffer_copy(frame.contents))
                if row["channel"] != self.channel:
                    row["anomaly"] = "unexpected_channel"
                elif not row["extended"] and row["id"] > 0x7FF:
                    row["anomaly"] = "invalid_standard_id"
                elif row["fd"] and row["remote"]:
                    row["anomaly"] = "invalid_fd_remote"
                elif row["fd"] and getattr(self, "fd_enabled", None) is False:
                    row["anomaly"] = "fd_on_classic_channel"
                elif row["brs"] and not row["fd"]:
                    row["anomaly"] = "brs_on_classic_frame"
                self._check_startup(row)
                self.frames.put_nowait(row)
            except Full:
                self.dropped += 1

    def _check_startup(self, row):
        # A stale USB burst can contain plausible headers between malformed
        # ones. Mark uncertainty, never infer validity from a motor ID list.
        ts = row["ts"]
        if ts >= getattr(self, "_startup_end", 0):
            return
        if ts - self._last_callback > .002:
            self._bad_run = 0
        self._last_callback = ts
        if row.get("anomaly"):
            self._bad_run += 1
        elif self._bad_run >= 4:
            row["anomaly"] = "suspect_startup_burst"
        else:
            self._bad_run = 0

    def discover(self):
        return max(0, self.find_devices(self.context))

    def start(self, index, channel=0, rates=None):
        if not self.device_get(self.context, c.byref(self.device), index):
            raise OSError("Could not select DM adapter")
        if not self.device_open(self.device):
            self.device = Handle()
            raise OSError("Could not open DM adapter")
        self.channel = channel
        info = Bitrate()
        if not self.device_get_channel_baudrate(self.device, channel, c.byref(info)):
            raise OSError("Could not read adapter CAN bit rates")
        if rates is not None:
            info.channel, info.fd = channel, True
            info.nominal, info.data = rates
            if not self.device_set_channel_baudrate(self.device, channel, info):
                raise OSError("Could not configure adapter CAN bit rates")
        for attempt in range(3):
            if self.device_enable_channel(self.device, channel):
                break
            if attempt < 2:
                time.sleep(0.5)
        else:
            raise OSError("Could not enable adapter CAN channel")
        # Match the SDK demo: configuration replies and pre-enable traffic
        # must not enter the capture. No timed discard after registration.
        self.enabled = True
        self.fd_enabled = bool(info.fd)
        self._last_callback = time.monotonic()
        self._startup_end = self._last_callback + .05
        self._bad_run = 0
        self.device_hook_recv_callback(self.device, self.callback)
        return info

    def send_once(self, request):
        ident, ext = request["id"], request["extended"]
        data = bytes.fromhex(request["data"])
        if (not self.enabled or type(ext) is not bool or type(ident) is not int
                or not 0 <= ident <= (0x1fffffff if ext else 0x7ff) or len(data) > 8
                or not 0 < request["expiry"] - time.monotonic() <= .51):
            return False
        send = self.dll.dmcan_device_send_can
        send.argtypes = [Handle, c.c_uint8, c.c_uint32, c.c_bool, c.c_bool, c.c_bool,
                         c.c_bool, c.c_uint8, c.POINTER(c.c_uint8)]
        send.restype = c.c_bool
        return bool(send(self.device, self.channel, ident, False, ext, False, False,
                         len(data), (c.c_uint8 * 8)(*data)))

    def dispatch(self, request, stopped):
        result = {"tx": request["tx"], "ok": False}
        if stopped.is_set():
            return result
        if request.get("pulse") is not True:
            result["ok"] = self.send_once(request)
            return result
        import struct
        data = bytes.fromhex(request["data"])
        if len(data) != 8:
            return result
        words = struct.unpack(">hhhh", data)
        if (request["extended"] or request["id"] not in (0x200, 0x1ff, 0x2ff, 0x1fe, 0x2fe)
                or sum(bool(v) for v in words) != 1 or any(abs(v) > 100 for v in words)
                or not 0 < request["expiry"] - time.monotonic() <= .16):
            return result
        # Keep the return-to-zero independent of the Qt event loop and stdout.
        result["zero"] = False
        try:
            result["ok"] = self.send_once(request)
            if result["ok"]:
                stopped.wait(.030)
        finally:
            result["zero"] = self.send_once(dict(request, data="00"*8, expiry=time.monotonic()+.25))
        return result

    def close(self):
        disabled = True
        if self.device:
            try:
                if self.enabled:
                    disabled = self.device_disable_channel(self.device, self.channel)
            finally:
                self.enabled = False
                self.device_close(self.device)
                self.device = Handle()
        return disabled
        # SDK 1.1 can fault when destroying a context after enumeration on Windows.
        # The helper owns the context for its entire process lifetime.


def find_library(root):
    root = Path(root)
    for directory in (root, root / "_internal", root / ".local" / "can"):
        for name in ("dm_device.dll", "libdm_device.dll"):
            candidate = directory / name
            if candidate.is_file():
                return str(candidate)
    return ""

def install_runtime(root):
    import hashlib
    from tempfile import TemporaryDirectory
    from urllib.request import urlopen

    base = "https://raw.githubusercontent.com/dmBots/dm-device-sdk/36a8b3971dc35608701d128f353a32cad3ee6cdb/"
    assets = (
        ("dm_device.dll", "C%26C%2B%2B/lib/v1.1.0/windows/msvc/dm_device.dll",
         "dec6d79f25aee0422aa1908ad6cc68161e14408726265da8adbfffdc74645176"),
        ("libusb-1.0.dll", "Python/demo/libusb-1.0.dll",
         "40ffbce49f804d232691beee09fda8cd9c7b8c980fd627cb56cc857dffc1160c"),
    )
    target = Path(root) / ".local" / "can"
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target) as staging:
        staging = Path(staging)
        for name, url, expected in assets:
            with urlopen(base + url, timeout=12) as response:
                data = response.read(8 * 1024 * 1024 + 1)
            if hashlib.sha256(data).hexdigest() != expected:
                raise OSError(f"Invalid checksum: {name}")
            (staging / name).write_bytes(data)
        for name, _, _ in reversed(assets):
            (staging / name).replace(target / name)


WIRE_PREFIX = "INFINILOG_CAN "


def _windows_stream(which, mode):
    import msvcrt

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [c.c_int]
    kernel.GetStdHandle.restype = Handle
    handle = kernel.GetStdHandle(which)
    if handle is None or handle == Handle(-1).value:
        raise OSError("CAN helper requires redirected standard streams")
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_BINARY), mode, encoding="utf-8" if mode == "w" else None)


def run_helper(args):
    if sys.stdout is None:
        sys.stdout = _windows_stream(-11, "w")
    operation, path, *options = args
    adapter = None

    def publish(values):
        print(WIRE_PREFIX + json.dumps(values), flush=True)

    try:
        if operation == "install":
            install_runtime(path)
            publish({"installed": True})
            return 0
        adapter = DMCan(path)
        count = adapter.discover()
        if operation == "list":
            publish({"devices": count})
            return 0
        index = int(options[0])
        if not 0 <= index < count:
            raise OSError("DM adapter is unavailable or in use")
        rates = tuple(map(int, options[1:])) or None
        info = adapter.start(index, rates=rates)
        publish({"opened": [info.nominal, info.data, info.fd]})
        stopped = threading.Event()

        commands = Queue(maxsize=1)

        def read_stop():
            try:
                pipe = sys.stdin.buffer if sys.stdin is not None else _windows_stream(-10, "rb")
                while True:
                    line = pipe.readline(512)
                    if not line or line.strip() == b"stop":
                        break
                    try:
                        request = json.loads(line)
                        if isinstance(request, dict) and "tx" in request:
                            commands.put_nowait(request)
                    except (ValueError, Full):
                        continue
            finally:
                stopped.set()

        threading.Thread(target=read_stop, daemon=True).start()
        closed = False
        while True:
            if not closed and stopped.is_set():
                disabled = adapter.close()
                closed = True
            if not closed and not commands.empty():
                request = commands.get_nowait()
                try:
                    response = adapter.dispatch(request, stopped)
                except (OSError, AttributeError, KeyError, ValueError, TypeError):
                    response = {"tx": request["tx"], "ok": False}
                publish(response)
            try:
                first = adapter.frames.get_nowait() if closed else adapter.frames.get(timeout=0.1)
            except Empty:
                if closed:
                    break
                continue
            batch = [first]
            for _ in range(255):
                try:
                    batch.append(adapter.frames.get_nowait())
                except Empty:
                    break
            publish({"frames": batch, "dropped": adapter.dropped})
        if not disabled:
            raise OSError("DM adapter did not confirm channel shutdown")
        return 0
    except (OSError, AttributeError, ValueError) as exc:
        publish({"error": str(exc)})
        return 1
    finally:
        if adapter is not None:
            adapter.close()
