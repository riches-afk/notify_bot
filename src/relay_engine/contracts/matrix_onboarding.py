from typing import Protocol

from relay_engine.contracts.matrix_onboarding_login import MatrixOnboardingPrompts


class MatrixOnboardingInteraction(MatrixOnboardingPrompts, Protocol):
    async def show_sender(self, user_id: str, device_id: str) -> None: ...
