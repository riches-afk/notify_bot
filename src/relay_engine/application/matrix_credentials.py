import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import assert_never

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix import require_room_id
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError, MatrixReady
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import MatrixClientId, parse_matrix_client_id
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.matrix_managed_config import (
    validate_matrix_root,
    validate_matrix_storage,
)
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_storage import inspect_matrix_lifecycle
from relay_engine.infrastructure.secrets import SecretResolver


@dataclass(frozen=True, slots=True)
class MatrixCredentialsContext:
    ready: MatrixReady = field(repr=False)
    secrets: SecretProvider = field(repr=False)
    required_room: RequiredMatrixRoom | None = field(repr=False)
    options: MatrixOptions = field(repr=False)


def load_matrix_credentials(
    config: RelayConfig, *, environment: Mapping[str, str] | None = None,
    client_ids: frozenset[MatrixClientId] | None = None,
) -> Mapping[MatrixClientId, MatrixCredentialsContext]:
    """Load only selected managed identities into private, client-scoped contexts."""
    clients = {parse_matrix_client_id(client.id): client for client in config.clients
               if client.plugin == "matrix_e2ee"}
    selected = frozenset(clients) if client_ids is None else client_ids
    if not selected.issubset(clients):
        raise ConfigurationError("matrix_credentials", "unknown managed Matrix client")
    if config.matrix is None:
        return MappingProxyType({})
    layout = validate_matrix_root(Path(config.matrix.base_path))
    if selected:
        try:
            lifecycle = inspect_matrix_lifecycle(layout)
            if selected.intersection(lifecycle.retired_ids):
                raise MatrixStorageError("retired")
        except MatrixStorageError:
            raise ConfigurationError(
                "matrix_credentials", "managed Matrix lifecycle is unavailable or retired",
            ) from None
    ambient = SecretResolver(os.environ if environment is None else environment)
    contexts: dict[MatrixClientId, MatrixCredentialsContext] = {}
    for client_id in clients:
        if client_id not in selected:
            continue
        try:
            ready = read_matrix_credentials(layout.credential_path(client_id))
        except MatrixOnboardingError:
            raise ConfigurationError(
                "matrix_credentials", "ready credentials could not be read",
            ) from None
        store = str(layout.crypto_store_path(client_id))
        if ready.client_id != client_id or ready.crypto_store_path != store:
            raise ConfigurationError("matrix_credentials", "credentials do not match configuration")
        validate_matrix_storage(layout, client_id)
        options = MatrixOptions.model_validate({
            **clients[client_id].options, "crypto_store_path": store,
        })
        targets = tuple(target for target in config.targets if target.client_id == client_id)
        bound = next((target for target in targets if target.id == ready.target_id), None)
        if bound is None:
            raise ConfigurationError("matrix_credentials", "credentials do not match configuration")
        connection = ready.connection()
        references = (
            (options.homeserver_env, connection.homeserver),
            (options.user_id_env, connection.user_id),
            (options.device_id_env, connection.device_id),
            (options.access_token_env, connection.access_token),
            (options.pickle_key_env, connection.pickle_key),
        )
        values = dict(references)
        room_names = {target.destination["url_env"] for target in targets}
        if len(values) != len(references) or room_names.intersection(values):
            raise ConfigurationError("matrix_credentials", "conflicting credential reference names")
        values[bound.destination["url_env"]] = ready.room_id
        for index, target in enumerate(config.targets):
            if target.client_id != client_id:
                continue
            name = target.destination["url_env"]
            if name not in values:
                try:
                    values[name] = require_room_id(ambient.get(name))
                except (ConfigurationError, ValueConstraintError):
                    raise ConfigurationError(
                        f"targets.{index}.destination.url_env",
                        "Matrix room reference is invalid or unset",
                    ) from None
        match ready.schema_version:
            case 1:
                required = None
            case 2:
                required = RequiredMatrixRoom(connection, store, ready.room_id)
            case unreachable:
                assert_never(unreachable)
        contexts[client_id] = MatrixCredentialsContext(
            ready, SecretResolver(MappingProxyType(values)), required, options,
        )
    return MappingProxyType(contexts)
