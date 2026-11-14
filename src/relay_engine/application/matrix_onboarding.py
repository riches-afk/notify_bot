from pathlib import Path

from relay_engine.application.matrix_onboarding_login import login_matrix_onboarding
from relay_engine.application.matrix_onboarding_verification import verify_matrix_onboarding
from relay_engine.contracts.matrix_onboarding import MatrixOnboardingInteraction
from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.infrastructure.matrix_onboarding_config import MatrixOnboardingTarget
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.secrets import SecretResolver


async def complete_matrix_onboarding(
    binding: MatrixOnboardingTarget, credentials_path: Path, prompts: MatrixOnboardingInteraction,
    *, resume: bool = False,
) -> MatrixReady:
    with open_matrix_onboarding(
        credentials_path, Path(binding.options.crypto_store_path),
    ) as files:
        retained = await login_matrix_onboarding(binding, files, prompts, resume=resume)
        await prompts.show_sender(retained.user_id, retained.device_id)
        await verify_matrix_onboarding(
            MatrixOperatorSettings(
                binding.options, retained.connection(),
                resolve_proxy(binding.proxy, SecretResolver()),
            ),
            retained.room_id, prompts,
        )
        ready = MatrixReady.model_validate({**retained.model_dump(), "phase": "ready"})
        files.write(ready)
        return ready
