"""Shared discovery and bounded reads for HTTP, stdio and offline analysis."""
import json
import time


class SnapshotBus:
    def __init__(self):
        self.sources = {}

    def register(self, name, reader):
        if name in self.sources:
            raise ValueError("Duplicate source")
        self.sources[name] = reader

    def read(self):
        return {"captured_at": time.time(), "sources": {name: fn() for name, fn in self.sources.items()}}


def guide(tools):
    return """---
name: infinilog
description: Read local serial and CAN telemetry, inspect state, configure and verify INFINILOG.
---
Use the session URL and Bearer token supplied by the user. Never persist or echo credentials.
Start with GET /context (MCP read_context). Use GET /samples?limit=200&channels=1,2
or /can/frames?after=0&limit=200 for detail. Limit 1..1000. Samples and CAN are sequential
snapshots, not clock synchronized. GET /raw?limit=4096 for bytes.
GET /tools describes grants. POST /control with JSON {"tool":"get_state","args":{}}.
Poll GET /command-result?id=<id> until done, cancelled or failed. A queued ticket is not success.
Inspect current templates before replacing. Ask before device changes. Only use POST /send
with group and name from GET /commands under separate user authorization. Do not retry
a timed-out send. Use publish_analysis to show findings and verify via get_state.
""" + json.dumps(tools, ensure_ascii=False, indent=2)


def schema(api):
    paths = {}
    for path in api.endpoints + ["/commands", "/command-result", "/tools"]:
        args = {"/samples": ["limit", "channels", "from", "to"], "/raw": ["limit"],
                "/can/frames": ["limit", "after", "id"], "/command-result": ["id"]}.get(path, [])
        paths[path] = {"get": {"operationId": "read_" + path[1:].replace("/", "_").replace("-", "_"),
                               "parameters": [{"name": arg, "in": "query", "required": path == "/command-result",
                                               "schema": {"type": "string"}} for arg in args],
                               "responses": {"200": {"description": "JSON snapshot"}}}}
    for path in ("/control", "/send"):
        body = {"type": "object", "properties": {"group": {"type": "string"}, "name": {"type": "string"}},
                "required": ["name"]}
        if path == "/control":
            body = {"oneOf": [{"type": "object", "required": ["tool"], "properties": {
                "tool": {"const": name}, "args": {"type": "object", "additionalProperties": False,
                "properties": {key: {"description": value} for key, value in fields.items()}}}}
                for name, fields in api.TOOLS.items()]}
        paths[path] = {"post": {"operationId": path[1:], "requestBody": {"required": True,
            "content": {"application/json": {"schema": body}}},
            "responses": {"202": {"description": "Queued; poll result URL"}, "403": {"description": "Grant required"}}}}
    return {"openapi": "3.1.0", "info": {"title": "INFINILOG", "version": "1.5.0"},
            "servers": [{"url": api.url.removesuffix("/samples")}], "paths": paths,
            "components": {"securitySchemes": {"session": {"type": "http", "scheme": "bearer"}}},
            "security": [{"session": []}]}
