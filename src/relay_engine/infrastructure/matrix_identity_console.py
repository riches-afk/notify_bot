from relay_engine.domain.matrix_storage import MatrixClientId
from relay_engine.infrastructure.matrix_onboarding_console import MatrixOnboardingConsole


class MatrixIdentityConsole(MatrixOnboardingConsole):
    async def show_client_id(self, client_id: MatrixClientId) -> None:
        self._write(
            f"Managed Matrix client ID: {client_id!r}\n"
            f"Keep this ID. If interrupted, use matrix resume --client-id {client_id!r}.\n",
        )
