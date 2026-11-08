import os
import socket
import ssl
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from types import MappingProxyType
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class ResponseGate:
    timeout_seconds: float = 5
    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int = 200
    body: bytes = b"synthetic response"
    headers: tuple[tuple[str, str], ...] = ()
    gate: ResponseGate | None = None


@dataclass(frozen=True, slots=True)
class ReceivedRequest:
    path: str
    query: str
    headers: Mapping[str, str]


class HttpsServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, ssl_context: ssl.SSLContext, certificate_path: Path) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.ssl_context = ssl_context
        self.certificate_path = certificate_path
        self.records: Queue[ReceivedRequest] = Queue()
        self.disconnected = threading.Event()
        self._responses: Queue[HttpResponse] = Queue()
        self._gates: list[ResponseGate] = []
        self._errors: Queue[BaseException] = Queue()
        self.thread = threading.Thread(
            target=partial(self.serve_forever, poll_interval=0.01),
            name=f"https-fixture-{self.server_port}",
        )

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.server_port}"

    def enqueue(self, response: HttpResponse) -> None:
        if response.gate is not None:
            self._gates.append(response.gate)
        self._responses.put(response)

    def handle_error(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int],
    ) -> None:
        error = sys.exception()
        assert error is not None
        self._errors.put(error)


class _Handler(BaseHTTPRequestHandler):
    server: HttpsServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def handle(self) -> None:
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.server.disconnected.set()

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        self.server.records.put(ReceivedRequest(
            path=target.path, query=target.query,
            headers=MappingProxyType({name.lower(): value for name, value in self.headers.items()}),
        ))
        response = self.server._responses.get_nowait()
        try:
            if response.gate is not None:
                response.gate.entered.set()
                if not response.gate.release.wait(response.gate.timeout_seconds):
                    raise AssertionError("HTTPS fixture response gate timed out")
            self.send_response(response.status)
            for name, value in response.headers:
                self.send_header(name, value)
            if not any(name.lower() == "content-length" for name, _ in response.headers):
                self.send_header("Content-Length", str(len(response.body)))
            self.end_headers()
            self.wfile.write(response.body)
        finally:
            if response.gate is not None:
                response.gate.finished.set()

    def log_message(self, format: str, *args: str) -> None:
        return


@contextmanager
def https_server() -> Iterator[HttpsServer]:
    with TemporaryDirectory(prefix="relay-https-") as directory:
        certificate = Path(directory) / "certificate.pem"
        key = Path(directory) / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc", "-batch",
                "-config", os.devnull, "-subj", "/CN=relay-test-loopback", "-days", "1",
                "-addext", "subjectAltName=IP:127.0.0.1",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
                "-addext", "extendedKeyUsage=serverAuth",
                "-addext", "subjectKeyIdentifier=hash",
                "-keyout", str(key), "-out", str(certificate),
            ],
            check=True, capture_output=True, timeout=10,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certificate, key)
        trust = ssl.create_default_context(cafile=str(certificate))
        with HttpsServer(trust, certificate) as server:
            server.socket = tls.wrap_socket(
                server.socket, server_side=True, do_handshake_on_connect=False,
            )
            server.thread.start()
            try:
                yield server
            finally:
                for gate in server._gates:
                    gate.release.set()
                server.shutdown()
                server.server_close()
                server.thread.join()
                if not server._errors.empty():
                    raise server._errors.get_nowait()
