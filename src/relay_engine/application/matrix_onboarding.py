from pathlib import Path

from relay_engine.application.matrix_onboarding_login import login_matrix_onboarding
from relay_engine.contracts.matrix_onboarding import MatrixOnboardingInteraction
from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_config import MatrixOnboardingTarget
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_onboarding_tofu import onboarding_tofu_session
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.secrets import SecretResolver


async def complete_matrix_onboarding(
    binding: MatrixOnboardingTarget, credentials_path: Path, prompts: MatrixOnboardingInteraction,
    *, resume: bool = False, migrate_tofu: bool = False,
) -> MatrixReady:
    if migrate_tofu and not resume:
        raise MatrixOnboardingError("transition")
    with open_matrix_onboarding(
        credentials_path, Path(binding.options.crypto_store_path),
    ) as files:
        retained = await login_matrix_onboarding(
            binding, files, prompts, resume=resume, migrate_tofu=migrate_tofu,
        )
        await prompts.show_sender(retained.user_id, retained.device_id)
        assert retained.room_id is not None
        async with onboarding_tofu_session(
            MatrixOperatorSettings(
                binding.options, retained.connection(),
                resolve_proxy(binding.proxy, SecretResolver()),
            ),
            retained.room_id,
        ) as session:
            await session.coverage(initialize=isinstance(retained, MatrixProvisioning))
            if isinstance(retained, MatrixProvisioning):
                retained = MatrixVerifying.model_validate({
                    **retained.model_dump(), "phase": "verifying",
                })
                files.write(retained)
            await session.coverage()
        ready = MatrixReady.model_validate({**retained.model_dump(), "phase": "ready"})
        files.write(ready)
        return ready
