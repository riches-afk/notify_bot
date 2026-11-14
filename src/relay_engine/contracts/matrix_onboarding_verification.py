from typing import Protocol

from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
)


class MatrixVerificationPrompts(Protocol):
    async def prepare_device(self, device: MatrixVerificationDevice) -> None: ...

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None: ...
