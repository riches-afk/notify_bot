from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import web

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.infrastructure.matrix_api import AsyncClientConfig
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationKey,
    KeyVerificationMac,
    Sas,
    SyncResponse,
    ToDeviceEvent,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from relay_engine.infrastructure.matrix_transport import MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.infrastructure.matrix_device_fixture import SignedDevice, query_response
from tests.sources.tls_fixture import tls_certificate


class SasExchangeFixture(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(matrix_logging_scope())
        self.root = Path(self.stack.enter_context(TemporaryDirectory(
            prefix="matrix-sas-", dir="runtime",
        ))).absolute()
        self.tls = self.stack.enter_context(tls_certificate(prefix=str(self.root / "tls-")))

    async def asyncSetUp(self) -> None:
        self.signed = SignedDevice()
        self.queries = 0
        self.query_hook: Callable[[], None] | None = None
        app = web.Application()
        app.router.add_post("/_matrix/client/v3/keys/query", self.query)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=self.tls.server_context)
        await site.start()
        self.connection = MatrixConnection(
            f"https://127.0.0.1:{runner.addresses[0][1]}", "@local:fixture.invalid", "LOCAL",
            "test-access-token", "test-pickle-key-" * 3,
        )
        self.path = self.root / "crypto"
        self.state = self.stack.enter_context(create_matrix_state(self.connection, self.path))
        self.store = self.state.attach_store()
        self.client = OnboardingSasClient(MatrixTransportConfig(
            self.connection, ssl_context=self.tls.client_context, store_path=str(self.path),
            sdk_config=AsyncClientConfig(store=self.state.store_factory, store_name="crypto.db",
                                         pickle_key=self.connection.pickle_key),
        ), MatrixTransportPolicy("!test:fixture.invalid"))
        self.client.restore_login(self.connection.user_id, self.connection.device_id,
                                  self.connection.access_token)
        self.client.enable_sas_proofs()
        self.addAsyncCleanup(self.client.close)
        self.peer = OlmDevice(self.signed.user_id, self.signed.device_id, {
            "ed25519": self.signed.account.ed25519_key.to_base64(),
            "curve25519": self.signed.account.curve25519_key.to_base64(),
        })
        self.client.device_store[self.peer.user_id][self.peer.id] = self.peer
        local = self.state.identity
        self.remote = Sas(self.peer.user_id, self.peer.id, self.peer.ed25519, OlmDevice(
            local.user_id, local.device_id,
            {"ed25519": local.ed25519, "curve25519": local.curve25519},
        ))
        self.transaction = self.remote.transaction_id
        self.sequence = 0

    async def query(self, request: web.Request) -> web.Response:
        self.queries += 1
        if self.query_hook is not None:
            self.query_hook()
        return web.json_response(query_response(self.signed))

    def event(self, message: ToDeviceMessage) -> ToDeviceEvent:
        event = ToDeviceEvent.parse_event({
            "sender": self.peer.user_id, "type": message.type, "content": message.content,
        })
        assert event is not None
        return event

    async def receive(self, message: ToDeviceMessage, *, sender: str | None = None) -> None:
        self.sequence += 1
        response = SyncResponse.from_dict({
            "next_batch": str(self.sequence), "rooms": {},
            "to_device": {"events": [{"sender": self.peer.user_id if sender is None else sender,
                                      "type": message.type, "content": message.content}]},
        })
        await self.client.receive_response(response)

    async def exchange(self) -> None:
        await self.receive(self.remote.start_verification())
        self.sas = self.client.key_verifications[self.transaction]
        accept = self.event(self.sas.accept_verification())
        assert isinstance(accept, KeyVerificationAccept)
        accept.sender = self.connection.user_id
        self.remote.receive_accept_event(accept)
        await self.receive(self.remote.share_key())
        key = self.event(self.sas.share_key())
        assert isinstance(key, KeyVerificationKey)
        key.sender = self.connection.user_id
        self.remote.receive_key_event(key)
        self.assertEqual(self.sas.get_emoji(), self.remote.get_emoji())
        self.prompt = await self.client.sas_prompt(self.transaction)

    async def confirm(self) -> ToDeviceMessage:
        message = await self.client.confirm_sas(self.prompt)
        mac = self.event(message)
        assert isinstance(mac, KeyVerificationMac)
        mac.sender = self.connection.user_id
        self.remote.receive_mac_event(mac)
        return message

    def remote_mac(self) -> ToDeviceMessage:
        self.remote.accept_sas()
        return self.remote.get_mac()

    def assert_untrusted(self) -> None:
        self.assertIsNone(self.store.read_pin(self.peer.user_id, self.peer.id))
        self.assertFalse(self.store.is_device_verified(self.peer))
        self.assertFalse(self.peer.verified)

    def assert_reopened(self) -> None:
        self.state.close()
        with open_matrix_state(replace(self.connection), self.path) as reopened:
            store = reopened.attach_store()
            pin = store.read_pin(self.peer.user_id, self.peer.id)
            assert pin is not None
            self.assertEqual((pin.ed25519, pin.curve25519),
                             (self.peer.ed25519, self.peer.curve25519))
            self.assertFalse(pin.revoked)
            restored = store.load_device_keys()[self.peer.user_id][self.peer.id]
            self.assertTrue(restored.verified)
            self.assertTrue(store.is_device_verified(restored))
