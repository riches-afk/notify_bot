from __future__ import annotations

import asyncio
import ssl
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_operator_provision import provision_matrix_identity
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationCancel,
    KeyVerificationKey,
    KeyVerificationMac,
    KeyVerificationStart,
    ToDeviceEvent,
)
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboarding_nio import matrix_peer
from tests.manual.matrix_onboarding_server import matrix_onboarding_server

if TYPE_CHECKING:
    from relay_engine.domain.matrix_onboarding_verification import (
        MatrixEmojiChallenge,
        MatrixVerificationDevice,
        MatrixVerificationReport,
    )
    from relay_engine.infrastructure.matrix_sas_api import ToDeviceMessage
    from tests.manual.matrix_onboarding_nio import MatrixPeer


class VerificationPrompts:
    def __init__(self, fixture: MatrixOnboardingVerificationFixture) -> None:
        self.fixture = fixture
        self.local_first = True
        self.initiator: tuple[str, str] | None = None
        self.decision: Literal["confirm", "reject", "cancel"] | None = "confirm"
        self.challenges: list[MatrixEmojiChallenge] = []
        self.prepared: list[MatrixVerificationDevice] = []
        self.displayed = asyncio.Event()
        self.comparisons: asyncio.Queue[MatrixEmojiChallenge] = asyncio.Queue()
        self.release = asyncio.Event()
        self.release.set()
        self.after_compare: Callable[[], Awaitable[None]] | None = None

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        self.prepared.append(device)
        peer = self.fixture.peers[self.initiator or (device.user_id, device.device_id)]
        self.fixture.spawn(self.fixture.remote(peer, self.local_first))

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> Literal[
        "confirm", "reject", "cancel",
    ] | None:
        await self.fixture.emoji_ready.wait()
        peer = self.fixture.peers[(challenge.device.user_id, challenge.device.device_id)]
        remote = peer.client.key_verifications[challenge.transaction_id]
        self.fixture.assertEqual(challenge.emoji, tuple(remote.get_emoji()))
        self.fixture.assertEqual(len(challenge.emoji), 7)
        self.challenges.append(challenge)
        self.comparisons.put_nowait(challenge)
        self.displayed.set()
        await self.release.wait()
        if not self.local_first:
            await self.fixture.local_mac_received.wait()
        if self.after_compare is not None:
            await self.after_compare()
        return self.decision


class MatrixOnboardingVerificationFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(
            dir="runtime", prefix="matrix-onboarding-verification-",
        )))
        self.server = await self.stack.enter_async_context(matrix_onboarding_server())
        certificate = self.server.client_ssl_context.get_ca_certs(binary_form=True)[0]
        ca = self.root / "ca.pem"
        ca.write_text(ssl.DER_cert_to_PEM_cert(certificate), encoding="ascii")
        self.stack.enter_context(patch.dict("os.environ", SSL_CERT_FILE=str(ca)))
        self.sender = self.server.provision_device(self.server.account("sender"), "ENGINE")
        self.crypto = self.root / "crypto"
        self.settings = MatrixOperatorSettings(
            MatrixOptions(crypto_store_path=str(self.crypto), timeout_seconds=10),
            MatrixConnection(self.server.url, self.sender.user_id, self.sender.device_id,
                             self.sender.access_token, "fixture-pickle-key-" * 3),
        )
        await provision_matrix_identity(self.settings, self.server.room_id)
        self.peers: dict[tuple[str, str], MatrixPeer] = {}
        self.remote_tasks: list[asyncio.Task[None]] = []
        self.service_tasks: list[asyncio.Task[MatrixVerificationReport]] = []
        self.emoji_ready = asyncio.Event()
        self.peer_confirmed = asyncio.Event()
        self.peer_mac_pending = asyncio.Event()
        self.peer_mac_release = asyncio.Event()
        self.peer_mac_release.set()
        self.local_mac_received = asyncio.Event()
        self.confirmation_order: list[bool] = []
        native_event = MatrixSasDriver._event
        native_confirm = OnboardingSasClient.confirm_key_verification

        def event(driver: MatrixSasDriver, received: ToDeviceEvent) -> None:
            native_event(driver, received)
            if isinstance(received, KeyVerificationMac):
                self.local_mac_received.set()

        def confirm(client: OnboardingSasClient, transaction_id: str) -> ToDeviceMessage:
            self.confirmation_order.append(bool(
                client.key_verifications[transaction_id].verified_devices,
            ))
            return native_confirm(client, transaction_id)

        self.stack.enter_context(patch.object(MatrixSasDriver, "_event", event))
        self.stack.enter_context(patch.object(
            OnboardingSasClient, "confirm_key_verification", confirm,
        ))
        self.runtime = self.stack.enter_context(patch("relay_engine.application.runtime.Runtime"))
        self.prompts = VerificationPrompts(self)
        self.addAsyncCleanup(self.drain_remotes)
        await self.add_peer("receiver", "PEER")

    async def add_peer(self, user: str, device: str) -> MatrixPeer:
        identity = self.server.provision_device(self.server.account(user), device)
        peer = await self.stack.enter_async_context(matrix_peer(
            self.server, identity, self.root / f"peer-{len(self.peers)}",
        ))
        self.peers[(identity.user_id, identity.device_id)] = peer
        return peer

    def spawn(self, operation: Awaitable[None]) -> None:
        async def run() -> None:
            await operation
        self.remote_tasks.append(asyncio.create_task(run()))

    def start_verification(self) -> asyncio.Task[MatrixVerificationReport]:
        task = asyncio.create_task(self.verify())
        self.service_tasks.append(task)
        return task

    async def drain_remotes(self) -> None:
        tasks = (*self.remote_tasks, *self.service_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for peer in self.peers.values():
            for transaction, sas in tuple(peer.client.key_verifications.items()):
                if not sas.verified:
                    await peer.client.cancel_key_verification(transaction)

    async def remote(self, peer: MatrixPeer, local_first: bool) -> None:
        self.emoji_ready.clear()
        self.peer_confirmed.clear()
        self.local_mac_received.clear()
        response = await peer.refresh()
        if self.prompts.initiator is not None:
            device = peer.client.device_store[self.sender.user_id][self.sender.device_id]
            await peer.client.start_key_verification(device)
            return
        transaction: str | None = None
        confirmed = False
        while True:
            await peer.client.send_to_device_messages()
            for event in response.to_device_events:
                if isinstance(event, KeyVerificationCancel):
                    return
                if isinstance(event, KeyVerificationStart):
                    self.assertEqual((event.sender, event.from_device),
                                     (self.sender.user_id, self.sender.device_id))
                    self.assertIsNone(transaction)
                    transaction = event.transaction_id
                    await peer.client.accept_key_verification(transaction)
                if isinstance(event, KeyVerificationKey):
                    self.emoji_ready.set()
                if not confirmed and (
                    (isinstance(event, KeyVerificationKey) and not local_first)
                    or (isinstance(event, KeyVerificationMac) and local_first)
                ):
                    self.peer_mac_pending.set()
                    await self.peer_mac_release.wait()
                    assert transaction is not None
                    await peer.client.confirm_short_auth_string(transaction)
                    confirmed = True
                    self.peer_confirmed.set()
            if transaction is not None and peer.client.key_verifications[transaction].verified:
                return
            response = await peer.full_sync()

    async def verify(self) -> MatrixVerificationReport:
        from relay_engine.application.matrix_onboarding_verification import (
            verify_matrix_onboarding,
        )

        async with asyncio.timeout(15):
            return await verify_matrix_onboarding(
                self.settings, self.server.room_id, self.prompts,
            )

    def assert_trusted(self, user: str, device: str, expected: bool = True) -> None:
        with open_matrix_state(self.settings.connection, self.crypto) as state:
            store = state.attach_store()
            pin = store.read_pin(user, device)
            self.assertEqual(pin is not None and not pin.revoked, expected)
            cached = store.load_device_keys()[user].get(device)
            self.assertEqual(cached is not None and store.is_device_verified(cached), expected)

    def start_recipients(self) -> list[tuple[str, str]]:
        local = self.sender.user_id, self.sender.device_id
        return [record.recipient for record in self.server.verification_records
                if record.sender == local and record.event_type == "m.key.verification.start"]

    def assert_passive(self) -> None:
        self.runtime.assert_not_called()
        self.assertTrue(all(peer.room_key_count == 0 for peer in self.peers.values()))
        local = (self.sender.user_id, self.sender.device_id)
        requests = [key[3] for key in self.server.transactions if key[:2] == local]
        self.assertEqual(len(requests), len(set(requests)))
        self.assertEqual(self.server.timeline_count, 0)
        self.assertFalse(any(record.kind in {
            "room_send", "plaintext_room", "claim", "unknown",
        } for record in self.server.records))
        outgoing = [record for record in self.server.verification_records if record.sender == local]
        self.assertTrue(all(record.event_type in {
            "m.key.verification.start", "m.key.verification.key",
            "m.key.verification.mac", "m.key.verification.cancel",
        } for record in outgoing))
