"""A local OpenAI-compatible model endpoint for tests. No real spend.

Every chat completion reports a ``usage`` block with ``cost`` (OpenRouter style), so a
plugin can record the provider's own figure. ``/v1/models`` advertises a per-token price
that deliberately disagrees with that cost, so Hermes's own estimate differs.

Behaviour is set through ``POST /_admin/script`` with JSON:

    {"mode": "reply" | "runaway", "cost": 0.05, "reply": "ok",
     "prompt_tokens": 1000, "completion_tokens": 50}

``runaway`` answers every call with a tool call, forever. ``GET /_admin/calls`` returns
the list of calls served (model, stream flag, cost reported).

Run: ``python tests/mock_llm.py --port 18080``
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_ID = "mock/runaway-1"
# What /models advertises: $1 / $2 per million tokens. The reported cost per call is set
# separately (default $0.05), so Hermes's price-table estimate and the bill disagree.
ADVERTISED_PROMPT_PRICE = "0.000001"
ADVERTISED_COMPLETION_PRICE = "0.000002"


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.script = {
            "mode": "reply",
            "cost": 0.05,
            "reply": "ok",
            "prompt_tokens": 1000,
            "completion_tokens": 50,
            "delay": 0.0,
        }
        self.calls: list[dict] = []
        self.counter = 0


STATE = State()


def _usage(script: dict) -> dict:
    p, c = int(script["prompt_tokens"]), int(script["completion_tokens"])
    return {
        "prompt_tokens": p,
        "completion_tokens": c,
        "total_tokens": p + c,
        "cost": float(script["cost"]),
    }


def _message(script: dict, n: int) -> tuple[dict, str]:
    if script["mode"] == "runaway":
        # Vary the arguments so no identical-call guard trips: this is a model that keeps
        # finding "one more thing" to look at.
        call = {
            "id": f"call_{n}",
            "type": "function",
            "function": {
                "name": "todo",
                "arguments": json.dumps({"todos": [{"id": str(n), "content": f"step {n}", "status": "pending"}]}),
            },
        }
        return {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
    return {"role": "assistant", "content": script["reply"]}, "stop"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/v1/models", "/models"):
            return self._json(200, {"object": "list", "data": [{
                "id": MODEL_ID, "object": "model", "owned_by": "mock",
                "context_length": 128000,
                "pricing": {"prompt": ADVERTISED_PROMPT_PRICE, "completion": ADVERTISED_COMPLETION_PRICE},
            }]})
        if path == "/_admin/calls":
            with STATE.lock:
                return self._json(200, {"calls": list(STATE.calls)})
        if path == "/_admin/script":
            with STATE.lock:
                return self._json(200, dict(STATE.script))
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        body = self._body()
        if path == "/_admin/script":
            with STATE.lock:
                STATE.script.update(body)
                if body.get("reset_calls"):
                    STATE.calls.clear()
                return self._json(200, dict(STATE.script))
        if path not in ("/v1/chat/completions", "/chat/completions"):
            return self._json(404, {"error": "not found"})

        with STATE.lock:
            STATE.counter += 1
            n = STATE.counter
            script = dict(STATE.script)
            STATE.calls.append({
                "n": n, "t": time.time(), "model": body.get("model"),
                "stream": bool(body.get("stream")), "cost": float(script["cost"]),
                "usage_include": (body.get("usage") or {}).get("include"),
                "messages": len(body.get("messages") or []),
            })
        if script.get("delay"):
            time.sleep(float(script["delay"]))
        message, finish = _message(script, n)
        usage = _usage(script)
        rid = f"chatcmpl-mock-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if not body.get("stream"):
            return self._json(200, {
                "id": rid, "object": "chat.completion", "created": created, "model": MODEL_ID,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": usage,
            })

        # Server-sent events, OpenAI chunk shape; usage rides a final choiceless chunk.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(obj) -> None:
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
            self.wfile.flush()

        base = {"id": rid, "object": "chat.completion.chunk", "created": created, "model": MODEL_ID}
        if message.get("tool_calls"):
            tc = message["tool_calls"][0]
            emit({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{
                "index": 0, "id": tc["id"], "type": "function",
                "function": {"name": tc["function"]["name"], "arguments": tc["function"]["arguments"]},
            }]}, "finish_reason": None}]})
        else:
            emit({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": message["content"]},
                                       "finish_reason": None}]})
        emit({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        emit({**base, "choices": [], "usage": usage})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def serve(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18080)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock LLM on http://127.0.0.1:{args.port}/v1", flush=True)
    srv.serve_forever()
