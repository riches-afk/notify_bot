from __future__ import annotations

import asyncio
from typing import Literal

from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
)
from tests.application.matrix_onboarding_completion_fixture import (
    CompletionPrompts,
    MatrixOnboardingCompletionFixture,
)


class SasCompletionPrompts(CompletionPrompts):
    def __init__(self, fixture: MatrixOnboardingSasCompletionFixture) -> None:
        super().__init__(fixture)
        self.fixture = fixture
        self.decision: MatrixSasDecision = "confirm"
        self.comparing = asyncio.Event()
        self.confirm_release = asyncio.Event()
        self.confirm_release.set()

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        self.prepared.append((device.user_id, device.device_id))
        assert self.sender is not None
        peer = self.fixture.peers[(device.user_id, device.device_id)]
        self.fixture.remote_tasks.append(asyncio.create_task(peer.verify(*self.sender)))

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        peer = self.fixture.peers[(challenge.device.user_id, challenge.device.device_id)]
        await peer.emoji_ready.wait()
        self.fixture.assertEqual(challenge.emoji, peer.emoji)
        self.fixture.assertEqual(len(challenge.emoji), 7)
        self.comparing.set()
        await self.confirm_release.wait()
        return self.decision


class MatrixOnboardingSasCompletionFixture(MatrixOnboardingCompletionFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.remote_tasks: list[asyncio.Task[None]] = []
        self.sas_prompts = SasCompletionPrompts(self)
        self.completion_prompts = self.sas_prompts
        self.addAsyncCleanup(self.drain_remotes)

    async def drain_remotes(self) -> None:
        for task in self.remote_tasks:
            task.cancel()
        await asyncio.gather(*self.remote_tasks, return_exceptions=True)

    async def complete(
        self, *, resume: bool = False, migrate_tofu: bool = False,
        trust_mode: Literal["sas", "tofu"] | None = None,
    ) -> MatrixReady:
        ready = await super().complete(
            resume=resume, migrate_tofu=migrate_tofu, trust_mode=trust_mode,
        )
        await asyncio.gather(*self.remote_tasks)
        return ready
