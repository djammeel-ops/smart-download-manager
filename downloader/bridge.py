"""Local HTTP bridge so the browser extension can send links to the app.

Listens only on 127.0.0.1. Requests must carry the header ``X-DM-Client`` which
regular web pages cannot send cross-origin without a CORS preflight (which we
never approve for web origins), so random websites cannot queue downloads.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Callable

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 6801


class _Handler(BaseHTTPRequestHandler):
    on_add: Callable[[dict], None] = staticmethod(lambda payload: None)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _allowed_origin(self) -> str | None:
        origin = self.headers.get("Origin", "")
        if origin.startswith(("chrome-extension://", "moz-extension://", "extension://")):
            return origin
        return None

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        origin = self._allowed_origin()
        if not origin:
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-DM-Client")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.startswith("/ping"):
            self._send_json(200, {"ok": True, "app": "smart-download-manager"})
        else:
            self._send_json(404, {"ok": False})

    def do_POST(self) -> None:
        if self.path != "/add" or not self.headers.get("X-DM-Client"):
            self._send_json(403, {"ok": False, "error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            url = str(payload.get("url", "")).strip()
            if not url.lower().startswith(("http://", "https://")):
                self._send_json(400, {"ok": False, "error": "invalid url"})
                return
            type(self).on_add(payload)
            self._send_json(200, {"ok": True})
        except Exception as exc:  # pragma: no cover - defensive
            self._send_json(500, {"ok": False, "error": str(exc)})


class BrowserBridge:
    """Runs the local HTTP server in a background thread."""

    def __init__(self, on_add: Callable[[dict], None], port: int = BRIDGE_PORT) -> None:
        handler = type("BoundHandler", (_Handler,), {"on_add": staticmethod(on_add)})
        self.server = ThreadingHTTPServer((BRIDGE_HOST, port), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server.server_port

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
