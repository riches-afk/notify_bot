import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix import MatrixConnection, MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import Content, DeliveryRequest, TextContent


def request(content: Content | None = None, delivery_id: str = "delivery") -> DeliveryRequest:
    return DeliveryRequest(
        delivery_id=delivery_id, event_id="event", route_id="route", target_id="target",
        destination={"url_env": "MATRIX_ROOM_ID"},
        content=TextContent(text="synthetic message") if content is None else content,
    )


async def turn() -> None:
    settled: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(settled.set_result, None)
    await settled


class MatrixSecrets:
    def __init__(self) -> None:
        self.values = {
            "MATRIX_HOMESERVER": "https://matrix.example.invalid",
            "MATRIX_USER_ID": "@relay:example.invalid", "MATRIX_DEVICE_ID": "RELAY_DEVICE",
            "MATRIX_ACCESS_TOKEN": "synthetic-private-token",
            "MATRIX_PICKLE_KEY": "synthetic-pickle-key-0123456789-ABCDEF",
            "MATRIX_ROOM_ID": "!room:example.invalid",
        }
        self.lookups: list[str] = []

    def get(self, name: str) -> str:
        self.lookups.append(name)
        try:
            return self.values[name]
        except KeyError:
            raise ConfigurationError("synthetic-private-marker", "private missing name") from None


class RecordingMatrixSession:
    def __init__(self) -> None:
        self.messages: list[MatrixMessage] = []
        self.events: list[str] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.cancel_requested = asyncio.Event()
        self.close_entered = asyncio.Event()
        self.close_release = asyncio.Event()
        self.close_release.set()
        self.cancellations: list[asyncio.CancelledError] = []
        self.failure: MatrixSessionError | RuntimeError | asyncio.CancelledError | None = None
        self.close_failure: RuntimeError | None = None
        self.active = 0
        self.peak = 0
        self.closes = 0

    async def send_encrypted(self, message: MatrixMessage) -> MatrixReceipt:
        self.active += 1
        self.peak = max(self.active, self.peak)
        self.messages.append(message)
        self.events.append("send_entered")
        self.entered.set()
        try:
            try:
                await self.release.wait()
            except asyncio.CancelledError as interrupted:
                self.cancellations.append(interrupted)
                self.cancel_requested.set()
                await self.release.wait()
            if self.failure is not None:
                raise self.failure
            return MatrixReceipt("$synthetic-event")
        finally:
            self.active -= 1
            self.events.append("send_drained")

    async def aclose(self) -> None:
        self.closes += 1
        self.events.append("close_entered")
        self.close_entered.set()
        await self.close_release.wait()
        if self.close_failure is not None:
            raise self.close_failure
        self.events.append("close_drained")


class RecordingMatrixSessions:
    def __init__(self) -> None:
        self.session = RecordingMatrixSession()
        self.calls: list[tuple[MatrixOptions, MatrixConnection]] = []
        self.failure: MatrixSessionError | RuntimeError | None = None

    def __call__(self, options: MatrixOptions, connection: MatrixConnection) -> MatrixSession:
        self.calls.append((options, connection))
        if self.failure is not None:
            raise self.failure
        return self.session


class MatrixFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.secrets = MatrixSecrets()
        self.sessions = RecordingMatrixSessions()
        self.session = self.sessions.session
        self.factory = MatrixClientFactory(self.secrets, self.sessions)
        self.client = self.factory.create(MatrixOptions())

    async def asyncTearDown(self) -> None:
        self.session.release.set()
        self.session.close_release.set()
        await self.client.aclose()
