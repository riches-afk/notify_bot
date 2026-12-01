import asyncio
import json
import socket
import ssl
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from types import MappingProxyType

import httpx2
import pytest
from openai import DefaultAsyncHttpx2Client
from pydantic import JsonValue, TypeAdapter

from relay_engine.infrastructure.llm_config import ResolvedLlmConfiguration
from relay_engine.infrastructure.llm_schema import LlmConfig, LlmNodeConfig
from tests.sources.tls_fixture import TlsCertificate, tls_certificate


@dataclass(frozen=True, slots=True)
class Gate:
    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)


@dataclass(frozen=True, slots=True)
class Response:
    body: bytes
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()
    gate: Gate | None = None
    content_type: str = "application/json"


@dataclass(frozen=True, slots=True)
class Request:
    path: str
    headers: Mapping[str, str]
    body: JsonValue


def completion(**changes: JsonValue) -> bytes:
    body: dict[str, JsonValue] = {
        "id": "response-canary", "model": "provider-model", "created": 1,
        "object": "chat.completion", "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "reply-canary"},
        }],
    }
    body.update(changes)
    return json.dumps(body).encode()


def choice(**changes: JsonValue) -> list[JsonValue]:
    value: dict[str, JsonValue] = {
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "reply-canary"},
    }
    value.update(changes)
    return [value]


class LlmServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, tls: TlsCertificate) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.tls = tls
        self.records: list[Request] = []
        self.responses: Queue[Response] = Queue()
        self.gates: list[Gate] = []
        self.errors: Queue[BaseException] = Queue()
        self.thread = threading.Thread(target=partial(self.serve_forever, poll_interval=0.01))

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.server_port}"

    def enqueue(self, response: Response) -> None:
        if response.gate is not None:
            self.gates.append(response.gate)
        self.responses.put(response)

    def handle_error(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int],
    ) -> None:
        error = sys.exception()
        assert error is not None
        self.errors.put(error)


class _Handler(BaseHTTPRequestHandler):
    server: LlmServer
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def handle(self) -> None:
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.close_connection = True

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.records.append(Request(
            self.path, MappingProxyType({k.lower(): v for k, v in self.headers.items()}),
            TypeAdapter(JsonValue).validate_json(body),
        ))
        response = self.server.responses.get_nowait()
        if response.gate is not None:
            response.gate.entered.set()
            if not response.gate.release.wait(5):
                raise AssertionError("LLM response gate timed out")
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        for name, value in response.headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(response.body)

    def log_message(self, format: str, *args: str) -> None:
        return


@contextmanager
def llm_server() -> Iterator[LlmServer]:
    with tls_certificate(prefix="relay-llm-") as tls, LlmServer(tls) as server:
        server.socket = tls.server_context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False,
        )
        server.thread.start()
        try:
            yield server
        finally:
            for gate in server.gates:
                gate.release.set()
            server.shutdown()
            server.server_close()
            server.thread.join()
            if not server.errors.empty():
                raise server.errors.get_nowait()


def node(server: LlmServer, **options: JsonValue) -> LlmNodeConfig:
    return LlmNodeConfig.model_validate({
        "base_url": server.url + "/private-prefix/v1", "api_key_env": "LLM_KEY",
        "model": " model-canary ", "max_retries": 0, **options,
    })


def resolved(
    nodes: dict[str, LlmNodeConfig], *, debug: bool | None = None,
) -> ResolvedLlmConfiguration:
    config = LlmConfig(default_node="primary", nodes=nodes)
    if debug is not None:
        config = config.model_copy(update={"debug": debug})
    return ResolvedLlmConfiguration(
        config,
        MappingProxyType({"LLM_KEY": "key-canary", "OTHER_KEY": "other-key-canary"}),
    )


def trust_loopback(monkeypatch: pytest.MonkeyPatch, server: LlmServer) -> list[httpx2.AsyncClient]:
    clients: list[httpx2.AsyncClient] = []

    def factory(*, trust_env: bool, follow_redirects: bool, verify: bool) -> httpx2.AsyncClient:
        assert (trust_env, follow_redirects, verify) == (False, False, True)
        client = DefaultAsyncHttpx2Client(
            trust_env=trust_env, follow_redirects=follow_redirects,
            verify=server.tls.client_context,
        )
        clients.append(client)
        return client

    monkeypatch.setattr("relay_engine.infrastructure.llm_service.DefaultAsyncHttpx2Client", factory)
    return clients


async def entered(gate: Gate) -> None:
    assert await asyncio.to_thread(gate.entered.wait, 3), "request never reached loopback"
