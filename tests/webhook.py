"""A local webhook that records every POST, for alert tests.

``GET /_received`` returns everything received so far; ``POST /_reset`` clears it.
Run: ``python tests/webhook.py --port 18090``
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVED: list[dict] = []
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, code: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/") == "/_received":
            with LOCK:
                return self._json(200, list(RECEIVED))
        return self._json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if self.path.rstrip("/") == "/_reset":
            with LOCK:
                RECEIVED.clear()
            return self._json(200, {"ok": True})
        try:
            body = json.loads(raw or b"null")
        except json.JSONDecodeError:
            body = {"raw": raw.decode(errors="replace")}
        with LOCK:
            RECEIVED.append({"path": self.path, "body": body})
        return self._json(200, {"ok": True})


def serve(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18090)
    args = ap.parse_args()
    print(f"webhook on http://127.0.0.1:{args.port}/", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
