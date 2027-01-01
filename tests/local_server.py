"""A small HTTP server on this computer, for tests that send real requests."""

import ssl
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# (method, path with query, headers, body) -> (status, headers, body)
Answer = Callable[[str, str, Message, str], tuple[int, dict[str, str], str]]


@contextmanager
def local_server(answer: Answer, tls: ssl.SSLContext | None = None) -> Generator[str]:
    """Serve *answer* and give the URL of the server: https:// with *tls*."""

    class Handler(BaseHTTPRequestHandler):
        def _any(self):
            length = int(self.headers["Content-Length"] or 0)
            body = self.rfile.read(length).decode()
            status, headers, text = answer(self.command, self.path, self.headers, body)
            data = text.encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PUT = do_PATCH = do_POST = do_DELETE = _any

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"{'https' if tls else 'http'}://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
