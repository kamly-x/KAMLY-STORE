from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread


class HealthServer:
    """Small threaded HTTP listener, separate from PTB's polling event loop."""

    def __init__(self, port: int) -> None:
        self._ready = Event()

        ready = self._ready

        class Handler(BaseHTTPRequestHandler):
            def _respond(self, *, send_body: bool) -> None:
                if self.path != "/health":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not ready.is_set():
                    self.send_response(503)
                    body = b"starting\n"
                else:
                    self.send_response(200)
                    body = b"ok\n"
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if send_body:
                    self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
                self._respond(send_body=True)

            def do_HEAD(self) -> None:  # noqa: N802 - stdlib handler API
                self._respond(send_body=False)

            def log_message(self, format: str, *args) -> None:
                return

        self._server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.port = self._server.server_address[1]
        self._server.daemon_threads = True
        self._thread = Thread(target=self._server.serve_forever, name="kamly-health-http", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def mark_ready(self) -> None:
        self._ready.set()

    def mark_not_ready(self) -> None:
        self._ready.clear()

    def close(self) -> None:
        self.mark_not_ready()
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join(timeout=5)
        self._server.server_close()
