"""Authenticated loopback access to capture data and explicitly enabled presets."""
from dataclasses import dataclass
from collections import deque
from queue import Empty, Full, Queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import math
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class SampleRead:
    reader: str
    payload: dict
    received_at: float


class CommandGrant:
    """An immutable set of presets scoped to one serial connection."""

    def __init__(self, submit, port, presets):
        self.submit = submit
        self.port = port
        self.presets = presets
        self.revoked = threading.Event()

    def active(self):
        return not self.revoked.is_set()


class _LoopbackServer(ThreadingHTTPServer):
    def __init__(self, handler):
        self.slots = threading.BoundedSemaphore(4)
        super().__init__(("127.0.0.1", 0), handler)

    def process_request(self, request, address):
        if self.slots.acquire(blocking=False):
            super().process_request(request, address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class SampleReadServer:
    TOOLS = {
        "get_state": {},
        "navigate": {"page": "log|frames|load|summary|connection|commands|markers|ai|components|extensions"},
        "set_view": {"freeze": "boolean", "snap": "boolean", "follow_all": "boolean",
                     "workspace": "zero-based index", "language": "zh|en (next launch)"},
        "add_marker": {"time_s": "finite seconds", "label": "up to 40 characters"},
        "set_extension": {"id": "installed ID from get_state", "enabled": "boolean"},
        "record_csv": {"action": "start|stop|status; writes in AI-recordings, never accepts paths"},
        "can_capture": {"action": "discover|start|stop|status", "index": "zero-based device",
                        "clear_previous": "true required to start with retained frames"},
        "start_demo": {},
        "add_component": {"kind": "plot|value|imu|accel|button|slider", "side": "left|right|top|bottom"},
        "set_plot": {"index": "zero-based plot in active workspace", "auto_y": "boolean", "follow": "boolean",
                     "readout": "boolean", "crosshair": "boolean", "range_s": "[start, end] disables follow"},
        "refresh_ports": {},
        "disconnect": {},
        "set_serial": {"port": "listed port", "baud": "positive integer", "protocol": "JustFloat|FireWater|RawData",
                       "sample_rate": "integer Hz, zero for receive clock", "reconnect": "boolean",
                       "data_bits": "5|6|7|8", "parity": "N|E|O|M|S", "stop_bits": "1|1.5|2",
                       "flow": "none|rtscts|xonxoff|dsrdtr"},
        "set_display": {"theme": "installed theme ID from get_state", "window_s": "seconds", "sync_x": "boolean"},
        "set_channels": {"template": "channels template v1"},
        "set_workspaces": {"template": "workspaces template v1"},
        "set_presets": {"commands": "same JSON list as Commands → Export"},
        "publish_analysis": {"title": "string", "summary": "string", "metrics": "object of scalar values",
                             "range_s": "optional [start, end] in buffer seconds",
                             "anomalies_s": "optional timestamps inside range_s, max 32"},
    }
    def __init__(self, snapshot, names, can_reader=None):
        self.can_reader = can_reader
        self.snapshot = snapshot
        self.names = tuple(names)
        self.events = deque(maxlen=16)
        self.command_results = {}
        self.event_lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.command_grant = None
        self.control_grant = None
        self.control_queue = Queue(maxsize=16)
        from ai_catalog import SnapshotBus
        self.bus = SnapshotBus()
        self.bus.register("serial", lambda: self.read({"limit": ["50"]}))
        self.endpoints = ["/context", "/samples", "/raw"]
        if can_reader:
            self.bus.register("can", lambda: can_reader("/can/summary", {}))
            self.endpoints.extend(["/can/status", "/can/frames", "/can/statistics", "/can/summary"])
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(0.8)
                super().setup()

            def log_message(self, format, *args):
                pass

            def authorized(self):
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                           f"Bearer {bridge.token}".encode()):
                    self.send_error(401)
                    return False
                return True

            def respond_json(self, status, payload):
                data = json.dumps(payload, allow_nan=False, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if not self.authorized():
                    return
                try:
                    url = urlsplit(self.path)
                    if url.path == "/context":
                        payload = bridge.read_context()
                        self.respond_json(200, payload)
                        bridge.note_read(SampleRead(self.headers.get("X-Reader", "Local client")[:80], payload, time.time()))
                        return
                    if url.path == "/tools":
                        self.respond_json(200, {"control_enabled": bridge.control_enabled, "tools": bridge.TOOLS,
                                                "read_endpoints": bridge.endpoints, "schema": "/openapi.json", "guide": "/llms.txt"})
                        return
                    if url.path == "/openapi.json":
                        from ai_catalog import schema
                        self.respond_json(200, schema(bridge))
                        return
                    if url.path == "/llms.txt":
                        from ai_catalog import guide
                        data = guide(bridge.TOOLS).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    if url.path == "/commands":
                        grant = bridge.command_grant
                        if grant is None or not grant.active():
                            self.respond_json(403, {"error": "Command sending is disabled in INFINILOG"})
                        else:
                            self.respond_json(200, {
                                "port": grant.port,
                                "commands": [{"group": group, "name": name} for group, name in grant.presets],
                            })
                        return
                    if url.path == "/command-result":
                        ticket_id = parse_qs(url.query, max_num_fields=1).get("id", [""])[0]
                        with bridge.event_lock:
                            result = bridge.command_results.get(ticket_id)
                        self.respond_json(200 if result else 404, result or {"error": "Unknown or expired command id"})
                        return
                    if can_reader and url.path in ("/can/status","/can/frames","/can/statistics","/can/summary"):
                        payload = can_reader(url.path,parse_qs(url.query,max_num_fields=8))
                        self.respond_json(200,payload)
                        bridge.note_read(SampleRead(self.headers.get("X-Reader","Local client")[:80],payload,time.time()))
                        return
                    if url.path not in ("/samples", "/raw"):
                        self.send_error(404)
                        return
                    query = parse_qs(url.query, max_num_fields=8)
                    payload = bridge.read(query) if url.path == "/samples" else bridge.read_raw(query)
                except (ValueError, OverflowError):
                    self.send_error(400, "Invalid time range, channel list or limit")
                    return
                self.respond_json(200, payload)
                reader = self.headers.get("X-Reader", "Local client")[:80]
                bridge.note_read(SampleRead(reader, payload, time.time()))

            def do_POST(self):
                if not self.authorized():
                    return
                if self.path not in ("/send", "/control"):
                    self.send_error(404)
                    return
                if len(self.headers.get_all("Content-Length", [])) != 1 or self.headers.get("Transfer-Encoding"):
                    self.send_error(400, "Expected a single Content-Length")
                    return
                if self.headers.get_content_type() != "application/json":
                    self.send_error(415)
                    return
                try:
                    length = int(self.headers["Content-Length"])
                    if not 0 < length <= (65536 if self.path == "/control" else 4096):
                        self.send_error(413)
                        return
                    command = json.loads(self.rfile.read(length))
                    json.dumps(command, allow_nan=False)
                    reader = self.headers.get("X-Reader", "Local client")[:80]
                    if self.path == "/control":
                        status, payload = bridge.enqueue_control(command, reader)
                        self.respond_json(status, payload)
                        return
                    if (not isinstance(command, dict) or not command.keys() <= {"group", "name"}
                            or not isinstance(command.get("name"), str)
                            or not isinstance(command.get("group", ""), str)):
                        raise ValueError("Expected a group and preset name")
                except (ValueError, UnicodeError, TimeoutError, RecursionError):
                    self.send_error(400, "Expected a JSON object with group and name")
                    return
                reader = self.headers.get("X-Reader", "Local client")[:80]
                status, payload = bridge.queue_command(command.get("group", ""), command["name"], reader)
                self.respond_json(status, payload)

        self.server = _LoopbackServer(Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/samples"
        self.raw_segments = ()
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    @property
    def control_enabled(self):
        return self.control_grant is not None

    def set_control_enabled(self, enabled):
        self.control_grant = object() if enabled else None

    def enqueue_control(self, body, reader):
        grant = self.control_grant
        if grant is None:
            return 403, {"error": "AI control is disabled"}
        if (not isinstance(body, dict) or not isinstance(body.get("tool"), str)
                or body["tool"] not in self.TOOLS or not isinstance(body.get("args", {}), dict)):
            return 400, {"error": "Expected a known tool and an args object"}
        tool, args = body["tool"], body.get("args", {})
        if args.keys() - self.TOOLS[tool].keys():
            return 400, {"error": "Unexpected arguments"}
        ticket = secrets.token_hex(8)
        with self.event_lock:
            self.command_results[ticket] = {"status": "queued"}
        try:
            self.control_queue.put_nowait((grant, ticket, reader, tool, args))
        except Full:
            with self.event_lock:
                self.command_results.pop(ticket, None)
            return 429, {"error": "Control queue is full"}
        return 202, {"id": ticket, "status": "queued", "result": f"/command-result?id={ticket}"}

    def process_control(self, apply):
        for _ in range(4):
            try:
                grant, ticket, reader, tool, args = self.control_queue.get_nowait()
            except Empty:
                return
            report = {"id": ticket, "tool": tool, "args": args, "status": "cancelled"}
            if grant is self.control_grant:
                try:
                    result = apply(tool, args)
                    json.dumps(result, allow_nan=False)
                except (ValueError, TypeError, KeyError, OSError, OverflowError, IndexError, RecursionError, AttributeError) as exc:
                    report.update(status="failed", error=str(exc))
                else:
                    report.update(status="done", result=result)
            with self.event_lock:
                self.command_results[ticket] = report
                if len(self.command_results) > 64:
                    del self.command_results[next(iter(self.command_results))]
                self.events.append(SampleRead(reader, {"control": report}, time.time()))

    def read_context(self):
        snapshot = self.bus.read()
        result = snapshot["sources"].pop("serial")
        result.update(source="context", tools=self.TOOLS, control_enabled=self.control_enabled,
                      captured_at=snapshot["captured_at"], can=snapshot["sources"].pop("can", None),
                      sources=snapshot["sources"], endpoints=self.endpoints, schema="/openapi.json", guide="/llms.txt",
                      send_enabled=bool(self.command_grant and self.command_grant.active()))
        return result

    def read(self, query):
        limit = int(query.get("limit", ["200"])[0])
        start = float(query.get("from", ["-inf"])[0])
        end = float(query.get("to", ["inf"])[0])
        if not 1 <= limit <= 1000 or math.isnan(start) or math.isnan(end) or start > end:
            raise ValueError("Invalid sample range")
        names = self.names
        requested = query.get("channels")
        indices = (list(dict.fromkeys(int(value) - 1 for value in requested[0].split(",")))
                   if requested else list(range(len(names))))
        if any(not 0 <= index < len(names) for index in indices):
            raise ValueError("Invalid channel")
        times, samples = self.snapshot(start, end, limit)
        channels = [{"index": i + 1, "name": names[i]} for i in indices]
        rows = []
        if times is not None:
            for time_s, sample in zip(times, samples.T):
                values = [float(sample[i]) if i < len(sample) and math.isfinite(sample[i]) else None
                          for i in indices]
                rows.append([float(time_s), *values])
        return {"columns": ["time_s", *(channel["name"] for channel in channels)],
                "channels": channels, "rows": rows}

    def read_raw(self, query):
        remaining = int(query.get("limit", ["4096"])[0])
        if not 1 <= remaining <= 16384:
            raise ValueError("Invalid byte limit")
        chunks = []
        for timestamp, data in reversed(self.raw_segments):
            chunk = data[-remaining:]
            remaining -= len(chunk)
            chunks.append({"received_at": timestamp, "hex": chunk.hex(" "), "bytes": len(chunk)})
            if remaining == 0:
                break
        return {"chunks": chunks[::-1]}

    def note_read(self, event):
        with self.event_lock:
            self.events.append(event)

    def revoke_commands(self):
        grant = self.command_grant
        self.command_grant = None
        if grant is not None:
            grant.revoked.set()

    def queue_command(self, group, name, reader):
        grant = self.command_grant
        if grant is None or not grant.active():
            return 403, {"error": "Command sending is disabled in INFINILOG"}
        data = grant.presets.get((group, name))
        if data is None:
            return 404, {"error": "Preset not found or its name is ambiguous"}
        ticket = {"id": secrets.token_hex(8), "port": grant.port, "group": group, "name": name,
                  "hex": data.hex(" "), "bytes": len(data)}
        ticket_id = ticket["id"]
        with self.event_lock:
            self.command_results[ticket_id] = {"id": ticket_id, "status": "queued"}
            if len(self.command_results) > 64:
                del self.command_results[next(iter(self.command_results))]

        def completed(status, written):
            result = {**ticket, "status": status, "written": written}
            with self.event_lock:
                if ticket_id in self.command_results:
                    self.command_results[ticket_id] = result
                self.events.append(SampleRead(reader, {"command": result}, time.time()))

        if not grant.submit(data, completed=completed, permitted=grant.active):
            with self.event_lock:
                self.command_results.pop(ticket_id, None)
            return 409, {"error": "Serial port unavailable or send queue full"}
        return 202, {"id": ticket_id, "status": "queued", "result": f"/command-result?id={ticket_id}"}

    def drain(self):
        with self.event_lock:
            result = list(self.events)
            self.events.clear()
            return result

    def close(self):
        self.revoke_commands()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
