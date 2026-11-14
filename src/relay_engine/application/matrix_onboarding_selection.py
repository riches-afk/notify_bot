from collections.abc import Callable
from pathlib import Path

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.matrix_onboarding_config import (
    MatrixOnboardingTarget,
    bind_matrix_onboarding_target,
    matrix_onboarding_target_ids,
    read_matrix_onboarding_config,
)


def select_matrix_onboarding_target(
    config_path: Path, target_id: str | None = None,
    *, choose_target: Callable[[tuple[str, ...]], str] | None = None,
) -> MatrixOnboardingTarget:
    config = read_matrix_onboarding_config(config_path)
    target_ids = matrix_onboarding_target_ids(config)
    if target_id is None:
        if not target_ids:
            raise ConfigurationError("target_id", "a configured enabled Matrix target is required")
        if len(target_ids) == 1:
            target_id = target_ids[0]
        elif choose_target is not None:
            target_id = choose_target(target_ids)
        else:
            raise ConfigurationError("target_id", "a Matrix target selection is required")
    return bind_matrix_onboarding_target(config, target_id)
