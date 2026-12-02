import os
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.infrastructure.config_schema import ProxyConfig, RelayConfig
from relay_engine.infrastructure.dlq_config import read_dlq_configuration


@dataclass(frozen=True, slots=True)
class MatrixOnboardingTarget:
    client_id: MatrixClientId
    target_id: str
    options: MatrixOptions = field(repr=False)
    room_env: str
    config: RelayConfig = field(repr=False)
    proxy: ProxyConfig | None = field(default=None, repr=False)


def read_matrix_onboarding_config(path: Path) -> RelayConfig:
    config = read_dlq_configuration(path)
    if len({client.id for client in config.clients}) != len(config.clients):
        raise ConfigurationError("clients", "duplicate client IDs are not allowed")
    if len({target.id for target in config.targets}) != len(config.targets):
        raise ConfigurationError("targets", "duplicate target IDs are not allowed")
    return config


def matrix_onboarding_target_ids(config: RelayConfig) -> tuple[str, ...]:
    client_ids = {
        client.id for client in config.clients
        if client.enabled and client.plugin == "matrix_e2ee"
    }
    return tuple(target.id for target in config.targets if target.client_id in client_ids)


def bind_matrix_onboarding_target(config: RelayConfig, target_id: str) -> MatrixOnboardingTarget:
    targets = tuple(target for target in config.targets if target.id == target_id)
    if len(targets) != 1:
        raise ConfigurationError("target_id", "one configured Matrix target is required")
    target = targets[0]
    clients = tuple(client for client in config.clients if client.id == target.client_id)
    if len(clients) != 1 or not clients[0].enabled or clients[0].plugin != "matrix_e2ee":
        raise ConfigurationError("target_id", "target must belong to an enabled Matrix client")
    client = clients[0]
    if config.matrix is None:
        raise ConfigurationError("matrix", "Matrix root configuration is required")
    if "crypto_store_path" in client.options:
        raise ConfigurationError("matrix", "managed Matrix options forbid crypto_store_path")
    layout = MatrixStorageLayout(Path(os.path.abspath(config.matrix.base_path)))
    try:
        client_id = parse_matrix_client_id(client.id)
        options = MatrixOptions.model_validate({
            **client.options, "crypto_store_path": str(layout.crypto_store_path(client_id)),
        })
    except (ValidationError, ValueConstraintError):
        raise ConfigurationError("matrix", "invalid Matrix options") from None
    return MatrixOnboardingTarget(
        client_id=client_id, target_id=target.id, options=options,
        room_env=target.destination["url_env"], config=config, proxy=config.network.proxy,
    )
