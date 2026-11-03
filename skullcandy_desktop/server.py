# Skullcandy/crusher Desktop Companion — local web UI server.
#
# Runs an http server on localhost serving the bundled UI and a small JSON API.

from __future__ import annotations

import asyncio
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .device import Device

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def make_server(device: Device, host: str = "127.0.0.1", port: int = 8088) -> ThreadingHTTPServer:
    loop = asyncio.get_running_loop()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = (WEB_DIR / "index.html").read_bytes()
                self._send(200, body, "text/html; charset=utf-8")
            elif self.path == "/app.js":
                self._send(200, (WEB_DIR / "app.js").read_bytes(), "application/javascript")
            elif self.path == "/style.css":
                self._send(200, (WEB_DIR / "style.css").read_bytes(), "text/css")
            elif self.path == "/api/status":
                self._send(200, json.dumps(device.state.as_dict()).encode(), "application/json")
            else:
                self._send(404, b'{"error":"not found"}')

        def do_POST(self) -> None:
            if self.path == "/api/preset":
                length = int(self.headers.get("Content-Length", 0))
                try:
                    index = json.loads(self.rfile.read(length))["index"]
                    assert isinstance(index, int) and 0 <= index <= 9
                except Exception:
                    self._send(400, b'{"error":"bad request"}')
                    return
                asyncio.run_coroutine_threadsafe(device.set_preset(index), loop)
                self._send(202, b'{"ok":true}')
                return
            elif self.path == "/api/heartbeat":
                asyncio.run_coroutine_threadsafe(device.send_heartbeat(), loop)
                self._send(202, b'{"ok":true}')
                return
            self._send(404, b'{"error":"not found"}')

        def log_message(self, fmt, *args) -> None:  # keep the console tidy
            log.debug(fmt, *args)

    return ThreadingHTTPServer((host, port), Handler)


async def main(address: str, port: int = 8088, heartbeat: float = 5.0) -> None:
    device = Device(address, heartbeat_interval=heartbeat)

    server = make_server(device, port=port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logging.info("UI available at http://127.0.0.1:%d", port)

    await device.connect()
    # keep the asyncio loop alive while the CLI runs
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        server.shutdown()
        await device.disconnect()
