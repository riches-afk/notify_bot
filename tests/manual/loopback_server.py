import socket
import ssl
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer

from relay_engine.domain.errors import ValueConstraintError
from tests.sources.http_fixture import ResponseGate


class BoundedHttpServer(HTTPServer):
    request_queue_size = 4

    def __init__(self, handler: type[BaseHTTPRequestHandler], *, error_limit: int = 16) -> None:
        if not 1 <= error_limit <= 100:
            raise ValueConstraintError("fixture error limit must be in 1..100")
        super().__init__(("127.0.0.1", 0), handler)
        self.gate = ResponseGate(timeout_seconds=10)
        self.gate.release.set()
        self.request_count = 0
        self.disconnects = 0
        self.error_count = 0
        self.handler_errors = 0
        self._errors: deque[str] = deque(maxlen=error_limit)
        self._error_lock = threading.Lock()
        self.thread = threading.Thread(
            target=partial(self.serve_forever, poll_interval=0.01),
            name=f"phase7-loopback-{self.server_port}",
        )

    @property
    def errors(self) -> tuple[str, ...]:
        with self._error_lock:
            return tuple(self._errors)

    def record_error(self, code: str) -> None:
        with self._error_lock:
            self.error_count += 1
            self._errors.append(code)

    def handle_error(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int],
    ) -> None:
        self.handler_errors += 1
        self.record_error("handler")


class BoundedHandler(BaseHTTPRequestHandler):
    server: BoundedHttpServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def handle(self) -> None:
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, TimeoutError):
            self.server.disconnects += 1

    def respond(self, status: int, body: bytes = b"{}") -> None:
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def gated_response(self, status: int, body: bytes = b"{}") -> None:
        gate = self.server.gate
        gate.entered.set()
        try:
            if not gate.release.wait(gate.timeout_seconds):
                self.server.record_error("gate_timeout")
                self.respond(504)
            else:
                self.respond(status, body)
        finally:
            gate.finished.set()

    def log_message(self, format: str, *args: str) -> None:
        return


@contextmanager
def serve_loopback[ServerT: BoundedHttpServer](server: ServerT) -> Iterator[ServerT]:
    with server:
        server.thread.start()
        try:
            yield server
        finally:
            server.gate.release.set()
            server.shutdown()
            server.thread.join()
            if server.handler_errors:
                raise AssertionError("loopback fixture handler failed; inspect bounded error codes")
