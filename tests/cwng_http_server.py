"""A local HTTP server that speaks the CWNG service-token contract.

Used when a Docker CWNG container is not available. The handler is the
same FakeCwng that the unit tests use, served over real HTTP on localhost.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.cwng_fake import FakeCwng


class CwngHttpServer:
    """Serve ``fake`` on 127.0.0.1 and an ephemeral port."""

    def __init__(self, fake: FakeCwng | None = None):
        self.fake = fake or FakeCwng()
        handler_fake = self.fake

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                headers = dict(self.headers.items())
                status, payload = handler_fake.handle_http(
                    self.command, self.path.split("?", 1)[0], headers, body
                )
                if payload == "" or payload is None:
                    data = b""
                elif isinstance(payload, str):
                    data = payload.encode()
                else:
                    data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def do_GET(self):
                self._handle()

            def do_POST(self):
                self._handle()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
