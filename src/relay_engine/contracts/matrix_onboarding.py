from typing import Protocol

from relay_engine.contracts.matrix_onboarding_login import MatrixOnboardingPrompts
from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts


class MatrixOnboardingInteraction(MatrixOnboardingPrompts, MatrixVerificationPrompts, Protocol):
    async def show_sender(self, user_id: str, device_id: str) -> None: ...
