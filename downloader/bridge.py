"""Local HTTP bridge so the browser extension can send links to the app.

Security model:
* Listens only on 127.0.0.1.
* Only browser-extension origins (``chrome-extension://`` etc.) are accepted; regular
  web pages are refused, and their CORS preflights are never approved.
* Each extension must be **paired** once: the first time an unknown extension sends a
  link, the app asks the user to approve it. Approved origins are remembered, so a
  different (possibly malicious) extension installed later cannot queue downloads.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Callable

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 6801
MAX_BODY_BYTES = 256 * 1024
EXTENSION_SCHEMES = ("chrome-extension://", "moz-extension://", "extension://")


def _deny_all(_origin: str) -> bool:
    return False


class _Handler(BaseHTTPRequestHandler):
    on_add: Callable[[dict], None] = staticmethod(lambda payload: None)
    on_focus: Callable[[], None] = staticmethod(lambda: None)
    is_trusted: Callable[[str], bool] = staticmethod(_deny_all)
    request_pairing: Callable[[str], bool] = staticmethod(_deny_all)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _extension_origin(self) -> str | None:
        origin = self.headers.get("Origin", "")
        if origin.startswith(EXTENSION_SCHEMES):
            return origin.rstrip("/")
        return None

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        origin = self._extension_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        origin = self._extension_origin()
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
            origin = self._extension_origin()
            paired = bool(origin) and type(self).is_trusted(origin)
            self._send_json(200, {"ok": True, "app": "smart-download-manager", "paired": paired})
        else:
            self._send_json(404, {"ok": False})

    def do_POST(self) -> None:
        if (
            self.path == "/focus"
            and self.headers.get("X-DM-Client") == "desktop"
            and not self.headers.get("Origin")
        ):
            type(self).on_focus()
            self._send_json(200, {"ok": True})
            return
        origin = self._extension_origin()
        if self.path != "/add" or not self.headers.get("X-DM-Client") or not origin:
            self._send_json(403, {"ok": False, "error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > MAX_BODY_BYTES:
                self._send_json(413, {"ok": False, "error": "payload too large"})
                return
            payload = json.loads(self.rfile.read(length) or b"{}")
            url = str(payload.get("url", "")).strip()
            if not url.lower().startswith(("http://", "https://")):
                self._send_json(400, {"ok": False, "error": "invalid url"})
                return
            handler = type(self)
            if not handler.is_trusted(origin) and not handler.request_pairing(origin):
                self._send_json(403, {"ok": False, "error": "not_paired"})
                return
            handler.on_add(payload)
            self._send_json(200, {"ok": True})
        except Exception as exc:  # pragma: no cover - defensive
            self._send_json(500, {"ok": False, "error": str(exc)})


class BrowserBridge:
    """Runs the local HTTP server in a background thread.

    ``is_trusted(origin)`` tells whether an extension is already paired.
    ``request_pairing(origin)`` is called (on a server thread) for unknown extensions;
    it should ask the user and return True to approve. It may block while waiting.
    """

    def __init__(
        self,
        on_add: Callable[[dict], None],
        port: int = BRIDGE_PORT,
        is_trusted: Callable[[str], bool] = _deny_all,
        request_pairing: Callable[[str], bool] = _deny_all,
        on_focus: Callable[[], None] = lambda: None,
    ) -> None:
        handler = type(
            "BoundHandler",
            (_Handler,),
            {
                "on_add": staticmethod(on_add),
                "on_focus": staticmethod(on_focus),
                "is_trusted": staticmethod(is_trusted),
                "request_pairing": staticmethod(request_pairing),
            },
        )
        self.server = ThreadingHTTPServer((BRIDGE_HOST, port), handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server.server_port

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
