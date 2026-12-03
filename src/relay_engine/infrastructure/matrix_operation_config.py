import os
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_operations import MatrixOperationSelection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config_schema import ProxyConfig, RelayConfig
from relay_engine.infrastructure.dlq_config import read_dlq_configuration
from relay_engine.infrastructure.network_proxy import validate_proxy_bindings


@dataclass(frozen=True, slots=True)
class MatrixOperationConfig:
    options: MatrixOptions = field(repr=False)
    config: RelayConfig = field(repr=False)
    client_id: MatrixClientId
    destination: dict[str, JsonValue] | None = field(default=None, repr=False)
    proxy: ProxyConfig | None = field(default=None, repr=False)


def read_matrix_operation_config(
    selection: MatrixOperationSelection, *, validate_network: bool = False,
) -> MatrixOperationConfig:
    config = read_dlq_configuration(selection.config_path)
    if validate_network:
        validate_proxy_bindings(config)
    try:
        client_id = parse_matrix_client_id(selection.client_id)
    except ValueConstraintError:
        raise ConfigurationError("client_id", "a canonical Matrix client ID is required") from None
    clients = tuple(client for client in config.clients if client.id == client_id)
    if len(clients) != 1 or clients[0].plugin != "matrix_e2ee":
        raise ConfigurationError("client_id", "one configured Matrix client is required")
    if config.matrix is None:
        raise ConfigurationError("matrix", "Matrix root configuration is required")
    layout = MatrixStorageLayout(Path(os.path.abspath(config.matrix.base_path)))
    try:
        options = MatrixOptions.model_validate({
            **clients[0].options, "crypto_store_path": str(layout.crypto_store_path(client_id)),
        })
    except ValidationError:
        raise ConfigurationError("matrix", "invalid Matrix options") from None
    destination: dict[str, JsonValue] | None = None
    if selection.target_id is not None:
        targets = tuple(target for target in config.targets if target.id == selection.target_id)
        if len(targets) != 1 or targets[0].client_id != selection.client_id:
            raise ConfigurationError("target_id", "target must belong to the Matrix client")
        destination = {key: value for key, value in targets[0].destination.items()}
    return MatrixOperationConfig(options, config, client_id, destination, config.network.proxy)
