import asyncio
import json
import ssl
from base64 import b64encode
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from unittest.mock import patch

from aiohttp import ClientSession, web
from pydantic import JsonValue

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.infrastructure.matrix_api import OlmAccount, OutboundGroupSession
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import (
    MatrixRoomPermit,
    MatrixSharePermit,
    MatrixTransportPolicy,
)
from tests.manual.matrix_server import MatrixServer
from tests.sources.tls_fixture import tls_certificate


def guarded_client(
    server: MatrixServer, *, save: Callable[[], Awaitable[None]] | None = None,
    timeout: float = 2, tls: ssl.SSLContext | None = None,
) -> GuardedMatrixClient:
    identity = server.provision("sender", "SENDER")
    connection = MatrixConnection(
        server.url, identity.user_id, identity.device_id, identity.access_token, "k" * 32,
    )
    return GuardedMatrixClient(
        MatrixTransportConfig(connection, timeout, tls or server.client_ssl_context),
        MatrixTransportPolicy(server.room_id, save_account=save),
    )


def encrypted_content(room: str) -> tuple[MatrixRoomPermit, dict[str, JsonValue]]:
    session = OutboundGroupSession()
    session.shared = True
    sender_key = OlmAccount().identity_keys["curve25519"]
    permit = MatrixRoomPermit(room, "approved-tx", session.id, sender_key, "SENDER")
    return permit, {
        "algorithm": "m.megolm.v1.aes-sha2", "session_id": session.id,
        "sender_key": sender_key, "device_id": "SENDER",
        "ciphertext": session.encrypt(
            '{"room_id":"' + room + '","type":"m.room.message",'
            '"content":{"msgtype":"m.text","body":"private-native-plaintext"}}',
        ),
    }


def encrypted_keyshare() -> tuple[MatrixSharePermit, dict[str, JsonValue]]:
    sender, recipient = OlmAccount(), OlmAccount()
    recipient.generate_one_time_keys(1)
    recipient_key = recipient.identity_keys["curve25519"]
    session = sender.create_outbound_session(
        recipient_key, next(iter(recipient.one_time_keys["curve25519"].values())),
    )
    group = OutboundGroupSession()
    payload = json.dumps({
        "sender": "@sender:fixture.invalid", "sender_device": "SENDER",
        "keys": {"ed25519": sender.identity_keys["ed25519"]},
        "recipient": "@peer:fixture.invalid",
        "recipient_keys": {"ed25519": recipient.identity_keys["ed25519"]},
        "type": "m.room_key", "content": {
        "algorithm": "m.megolm.v1.aes-sha2", "room_id": "!loopback:fixture.invalid",
        "session_id": group.id, "session_key": group.session_key,
    }})
    message_type, ciphertext = session.encrypt(payload.encode()).to_parts()
    sender_key = sender.identity_keys["curve25519"]
    permit = MatrixSharePermit(frozenset({("@peer:fixture.invalid", "PEER")}), sender_key)
    return permit, {"messages": {"@peer:fixture.invalid": {"PEER": {
        "algorithm": "m.olm.v1.curve25519-aes-sha2", "sender_key": sender_key,
        "ciphertext": {recipient_key: {"type": message_type,
                                      "body": b64encode(ciphertext).decode().rstrip("=")}},
    }}}}


class RedirectServer:
    def __init__(self) -> None:
        self.requests = 0
        self.url = ""

    async def handle(self, request: web.Request) -> web.Response:
        self.requests += 1
        return web.Response(status=307, headers={"Location": self.url + "/redirect-target"})


@asynccontextmanager
async def redirect_server() -> AsyncIterator[tuple[RedirectServer, ssl.SSLContext]]:
    with tls_certificate(prefix="matrix-transport-redirect-") as tls:
        server = RedirectServer()
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", server.handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls.server_context)
            await site.start()
            server.url = f"https://127.0.0.1:{runner.addresses[0][1]}"
            yield server, tls.client_context
        finally:
            await runner.cleanup()


@dataclass(frozen=True, slots=True)
class MatrixCloseGate:
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)


@asynccontextmanager
async def held_http_close(*, failure: RuntimeError | None = None) -> AsyncIterator[MatrixCloseGate]:
    gate = MatrixCloseGate()
    original = ClientSession.close

    async def close(session: ClientSession) -> None:
        gate.entered.set()
        await gate.release.wait()
        await original(session)
        if failure is not None:
            raise failure

    with patch.object(ClientSession, "close", close):
        try:
            yield gate
        finally:
            gate.release.set()
