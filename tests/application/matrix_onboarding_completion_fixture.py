from __future__ import annotations

import asyncio

from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
)
from tests.application.matrix_onboarding_login_fixture import (
    LoginPrompts,
    MatrixOnboardingLoginFixture,
)
from tests.manual.matrix_onboard_peer import NativeSasPeer
from tests.manual.matrix_onboarding_nio import matrix_peer


class CompletionPrompts(LoginPrompts):
    def __init__(self, fixture: MatrixOnboardingCompletionFixture) -> None:
        super().__init__(fixture.account, fixture.server.url, fixture.server.room_id)
        self.fixture = fixture
        self.sender: tuple[str, str] | None = None
        self.displayed = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.decision: MatrixSasDecision | None = "confirm"
        self.prepared: list[tuple[str, str]] = []

    async def show_sender(self, user_id: str, device_id: str) -> None:
        self.sender = user_id, device_id

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        assert self.sender is not None
        pair = device.user_id, device.device_id
        self.prepared.append(pair)
        self.fixture.tasks.append(asyncio.create_task(
            self.fixture.peers[pair].verify(*self.sender),
        ))

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        peer = self.fixture.peers[(challenge.device.user_id, challenge.device.device_id)]
        await peer.emoji_ready.wait()
        self.fixture.assertEqual(challenge.emoji, peer.emoji)
        self.displayed.set()
        await self.release.wait()
        return self.decision


class MatrixOnboardingCompletionFixture(MatrixOnboardingLoginFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.peers: dict[tuple[str, str], NativeSasPeer] = {}
        self.tasks: list[asyncio.Task[None]] = []
        self.completion_prompts = CompletionPrompts(self)
        self.addAsyncCleanup(self.drain)
        await self.add_peer("receiver", "PEER")

    async def add_peer(self, user: str, device: str) -> None:
        identity = self.server.provision_device(self.server.account(user), device)
        peer = await self.stack.enter_async_context(matrix_peer(
            self.server, identity, self.root / f"peer-{len(self.peers)}",
        ))
        self.peers[(identity.user_id, device)] = NativeSasPeer(peer, identity)

    async def drain(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def complete(self, *, resume: bool = False) -> MatrixReady:
        from relay_engine.application.matrix_onboarding import complete_matrix_onboarding

        async with asyncio.timeout(20):
            return await complete_matrix_onboarding(
                self.binding, self.credentials, self.completion_prompts, resume=resume,
            )

    def assert_passive(self) -> None:
        self.assertFalse((self.root / "inbox.db").exists())
        self.assertEqual(self.server.timeline_count, 0)
        self.assertTrue(all(item.peer.room_key_count == 0 for item in self.peers.values()))
        self.assertFalse(any(record.kind in {
            "claim", "room_send", "plaintext_room", "unknown",
        } for record in self.server.records))
