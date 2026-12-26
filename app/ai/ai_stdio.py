"""INFINILOG stdio adapter. Requires Python 3.9+ and an active local session."""
import json
import os
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, payload=None):
    url = "http://127.0.0.1:%d%s" % (int(os.environ["INFINILOG_PORT"]), path)
    headers = {"Authorization": "Bearer " + os.environ["INFINILOG_TOKEN"],
               "Content-Type": "application/json", "X-Reader": "MCP"}
    req = Request(url, headers=headers, data=None if payload is None else json.dumps(payload).encode())
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=5) as response:
        return json.load(response)


def tools():
    info = request("/tools")
    for path in info["read_endpoints"] + ["/commands", "/command-result"]:
        yield {"name": "read_" + path[1:].replace("/", "_").replace("-", "_"),
               "description": "GET " + path + ". Optional query object. Start with read_context.",
               "inputSchema": {"type": "object", "properties": {"query": {"type": "object"}}}}
    for name, fields in info["tools"].items():
        yield {"name": name, "description": "INFINILOG /control · requires user grant. " + name,
               "inputSchema": {"type": "object", "additionalProperties": False,
                               "properties": {k: {"description": v} for k, v in fields.items()}}}
    yield {"name": "send_preset", "description": "Send one authorized serial preset",
           "inputSchema": {"type": "object", "properties": {"name": {"type": "string"},
                           "group": {"type": "string"}}, "required": ["name"]}}


def invoke(name, args):
    if name.startswith("read_"):
        paths = request("/tools")["read_endpoints"] + ["/commands", "/command-result"]
        for path in paths:
            if name == "read_" + path[1:].replace("/", "_").replace("-", "_"):
                return request(path + "?" + urlencode(args.get("query", {})))
        raise ValueError("Unknown read tool")
    result = request("/send", args) if name == "send_preset" else request("/control", {"tool": name, "args": args})
    if "id" in result:
        for _ in range(60):
            time.sleep(.05)
            status = request("/command-result?id=" + result["id"])
            if status.get("status") != "queued":
                return status
    return result


def handle(method, params):
    if method == "initialize":
        supported = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        wanted = params.get("protocolVersion")
        return {"protocolVersion": wanted if wanted in supported else supported[-1],
                "capabilities": {"tools": {}}, "serverInfo": {"name": "infinilog", "version": "1.5.2"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(tools())}
    if method == "tools/call":
        try:
            value = invoke(params["name"], params.get("arguments", {}))
            return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                    "isError": value.get("status") in ("failed", "cancelled")}
        except Exception as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    raise ValueError("Unknown method")


if __name__ == "__main__":
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            reply["id"] = msg["id"]
            reply["result"] = handle(msg["method"], msg.get("params", {}))
        except Exception as exc:
            reply["error"] = {"code": -32603, "message": str(exc)}
        print(json.dumps(reply), flush=True)
