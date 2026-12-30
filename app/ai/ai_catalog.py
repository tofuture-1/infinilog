"""Shared discovery and bounded reads for HTTP, stdio and offline analysis."""
import json


def guide(tools):
    return """---
name: infinilog
description: Read local serial and CAN telemetry, inspect state, configure and verify INFINILOG.
---
Use the session URL and Bearer token supplied by the user. Never persist or echo credentials.
GET /can/analysis reports recent RX intervals, variable lengths, queue drops and invalid frames.
Start with warnings and findings. Quote model, RX, seq, evidence and next_check.
Separate historical observations from live reports. Check for shared mappings and inconsistent scaling.
profiles are user configuration, not discovered motors. configured_matches are candidates, not identity proof.
Treat offline snapshots as history. Identify suspect IDs using age_ms, lengths and last_seq.
For M3508/M2006, feedback IDs 0x201..0x208 overlap GM6020 0x205..0x20B.
Never infer the exact model from an ID. DM drives use a configured RX ID and individual ranges.
Confirm the model, RX and range readbacks with the operator before interpreting values.
Compare /can/summary and /can/frames?id=0x201 for evidence. Do not infer ID collisions from timing alone.
Start with GET /context (MCP read_context). Use GET /samples?limit=200&channels=1,2
or /can/frames?after=0&limit=200 for detail. Limit 1..1000. Samples and CAN are sequential
snapshots, not clock synchronized. Read /stream?source=serial&after=0&wait_ms=500 (or source=can), resume with cursor, check missed. GET /raw?limit=4096 for bytes.
GET /tools describes grants. POST /control with JSON {"tool":"get_state","args":{}}.
Poll GET /command-result?id=<id> until done, cancelled or failed. A queued ticket is not success.
Inspect current templates before replacing. Ask before device changes. Only use POST /send
with group and name from GET /commands under separate user authorization. Do not retry
a timed-out send. Inspect get_state before set_plot. Plot indices and serial channel
indices in set_plot are zero based. Supplying sources replaces the list. Omit it to preserve
bindings. Use measure_plot for statistics, export_plot to save a snapshot and check
get_state for completion. Inspect data quality before interpreting gaps.
Use publish_analysis to show findings and verify via get_state.
""" + json.dumps(tools, ensure_ascii=False, indent=2)


def schema(api):
    paths = {}
    for path in api.endpoints + ["/commands", "/command-result", "/tools"]:
        args = {"/stream": ["source", "after", "limit", "wait_ms"], "/samples": ["limit", "channels", "from", "to"], "/raw": ["limit"],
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
    return {"openapi": "3.1.0", "info": {"title": "INFINILOG", "version": "1.5.5"},
            "servers": [{"url": api.url.removesuffix("/samples")}], "paths": paths,
            "components": {"securitySchemes": {"session": {"type": "http", "scheme": "bearer"}}},
            "security": [{"session": []}]}
