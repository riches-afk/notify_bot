from typing import Protocol

from relay_engine.contracts.matrix_onboarding import MatrixOnboardingInteraction
from relay_engine.domain.matrix_storage import MatrixClientId


class MatrixIdentityInteraction(MatrixOnboardingInteraction, Protocol):
    async def show_client_id(self, client_id: MatrixClientId) -> None: ...
