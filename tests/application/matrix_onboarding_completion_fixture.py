from __future__ import annotations

import asyncio
from typing import Literal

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
        self.sender: tuple[str, str] | None = None
        self.displayed = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.prepared: list[tuple[str, str]] = []

    async def show_sender(self, user_id: str, device_id: str) -> None:
        self.sender = user_id, device_id
        self.displayed.set()
        await self.release.wait()

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        raise AssertionError("TOFU onboarding must not initiate SAS")

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        raise AssertionError("TOFU onboarding must not compare SAS")


class MatrixOnboardingCompletionFixture(MatrixOnboardingLoginFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.peers: dict[tuple[str, str], NativeSasPeer] = {}
        self.completion_prompts = CompletionPrompts(self)
        await self.add_peer("receiver", "PEER")

    async def add_peer(self, user: str, device: str) -> None:
        identity = self.server.provision_device(self.server.account(user), device)
        peer = await self.stack.enter_async_context(matrix_peer(
            self.server, identity, self.root / f"peer-{len(self.peers)}",
        ))
        self.peers[(identity.user_id, device)] = NativeSasPeer(peer, identity)

    async def complete(
        self, *, resume: bool = False, migrate_tofu: bool = False,
        trust_mode: Literal["sas", "tofu"] | None = "tofu",
    ) -> MatrixReady:
        from relay_engine.application.matrix_onboarding import complete_matrix_onboarding

        async with asyncio.timeout(20):
            return await complete_matrix_onboarding(
                self.binding, self.credentials, self.completion_prompts, resume=resume,
                migrate_tofu=migrate_tofu, trust_mode=trust_mode,
            )

    def assert_passive(self) -> None:
        self.assertFalse((self.root / "inbox.db").exists())
        self.assertEqual(self.server.timeline_count, 0)
        self.assertFalse(self.server.verification_records)
        self.assertFalse(self.server.to_device)
        self.assertTrue(all(item.peer.room_key_count == 0 for item in self.peers.values()))
        self.assertFalse(any(record.kind in {
            "claim", "room_send", "plaintext_room", "unknown",
        } for record in self.server.records))
