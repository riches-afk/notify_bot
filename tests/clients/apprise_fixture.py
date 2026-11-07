import asyncio
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from unittest import IsolatedAsyncioTestCase

from pydantic import TypeAdapter

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.clients.apprise_client import AppriseClient
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.models import Content, DeliveryRequest, JsonValue, TextContent
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard
from relay_engine.infrastructure.secrets import SecretResolver


def request(content: Content | None = None) -> DeliveryRequest:
    return DeliveryRequest(
        delivery_id="delivery", event_id="event", route_id="route", target_id="target",
        destination={"url_env": "TEST_DESTINATION"},
        content=TextContent(text="synthetic message") if content is None else content,
    )


class LoopbackServer(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), LoopbackHandler)
        self.records: Queue[bytes] = Queue()
        self.status = 200
        self.loop = asyncio.get_running_loop()
        self.arrived = asyncio.Event()
        self.release = threading.Event()
        self.release.set()

    @property
    def url(self) -> str:
        return f"json://127.0.0.1:{self.server_port}/synthetic-token"

    def payload(self) -> dict[str, JsonValue]:
        return TypeAdapter(dict[str, JsonValue]).validate_json(self.records.get_nowait())


class LoopbackHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        assert isinstance(self.server, LoopbackServer)
        self.server.records.put(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.loop.call_soon_threadsafe(self.server.arrived.set)
        if not self.server.release.wait(5):
            raise TimeoutError("test HTTP gate timed out")
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(b"synthetic-response-marker")

    def log_message(self, format: str, *args: str) -> None:
        return


class AppriseFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.guard = SdkLoggingGuard()
        self.guard.__enter__()
        self.runner = ExecutorBlockingSendRunner(2)
        self.server = LoopbackServer()
        self.server_thread = threading.Thread(
            target=partial(self.server.serve_forever, poll_interval=0.01),
        )
        self.server_thread.start()
        self.environment = {"TEST_DESTINATION": self.server.url}
        self.client = AppriseClient(
            AppriseOptions(timeout_seconds=3), SecretResolver(self.environment), self.runner,
        )

    async def asyncTearDown(self) -> None:
        self.server.release.set()
        await self.client.aclose()
        await self.runner.aclose()
        self.guard.close()
        await asyncio.to_thread(self.server.shutdown)
        self.server.server_close()
        self.server_thread.join()
