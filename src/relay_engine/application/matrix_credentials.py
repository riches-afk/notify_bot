import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import assert_never

from relay_engine.application.matrix_onboarding_selection import select_matrix_onboarding_target
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials


@dataclass(frozen=True, slots=True)
class MatrixCredentialsContext:
    environment: Mapping[str, str] = field(repr=False)
    required_room: RequiredMatrixRoom | None = field(repr=False)


def matrix_credentials_context(
    config_path: Path, credentials_path: Path, *, working_directory: Path | None = None,
) -> MatrixCredentialsContext:
    try:
        ready = read_matrix_credentials(credentials_path)
    except MatrixOnboardingError:
        raise ConfigurationError(
            "matrix_credentials", "ready credentials could not be read",
        ) from None
    binding = select_matrix_onboarding_target(config_path, ready.target_id)
    options = binding.options
    store = ((Path.cwd() if working_directory is None else working_directory)
             / options.crypto_store_path)
    if (ready.client_id != binding.client_id
            or ready.crypto_store_path != os.path.abspath(store)):
        raise ConfigurationError("matrix_credentials", "credentials do not match configuration")
    connection = ready.connection()
    environment = dict(os.environ)
    for name, value in (
        (options.homeserver_env, connection.homeserver),
        (options.user_id_env, connection.user_id),
        (options.device_id_env, connection.device_id),
        (options.access_token_env, connection.access_token),
        (options.pickle_key_env, connection.pickle_key),
        (binding.room_env, ready.room_id),
    ):
        if name in environment and environment[name] != value:
            raise ConfigurationError(
                "matrix_credentials", "conflicting credential environment names",
            )
        environment[name] = value
    match ready.schema_version:
        case 1:
            required = None
        case 2:
            required = RequiredMatrixRoom(connection, ready.crypto_store_path, ready.room_id)
        case unreachable:
            assert_never(unreachable)
    return MatrixCredentialsContext(MappingProxyType(environment), required)


def matrix_credentials_environment(
    config_path: Path, credentials_path: Path,
) -> Mapping[str, str]:
    return matrix_credentials_context(config_path, credentials_path).environment
