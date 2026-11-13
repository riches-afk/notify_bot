from dataclasses import dataclass, field

from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_operations import MatrixOperationSelection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config_schema import ProxyConfig
from relay_engine.infrastructure.dlq_config import read_dlq_configuration
from relay_engine.infrastructure.network_proxy import validate_proxy_bindings


@dataclass(frozen=True, slots=True)
class MatrixOperationConfig:
    options: MatrixOptions = field(repr=False)
    destination: dict[str, JsonValue] | None = field(default=None, repr=False)
    proxy: ProxyConfig | None = field(default=None, repr=False)


def read_matrix_operation_config(
    selection: MatrixOperationSelection, *, validate_network: bool = False,
) -> MatrixOperationConfig:
    config = read_dlq_configuration(selection.config_path)
    if validate_network:
        validate_proxy_bindings(config)
    clients = tuple(client for client in config.clients if client.id == selection.client_id)
    if len(clients) != 1 or clients[0].plugin != "matrix_e2ee":
        raise ConfigurationError("client_id", "one configured Matrix client is required")
    try:
        options = MatrixOptions.model_validate(clients[0].options)
    except ValidationError:
        raise ConfigurationError("matrix", "invalid Matrix options") from None
    destination: dict[str, JsonValue] | None = None
    if selection.target_id is not None:
        targets = tuple(target for target in config.targets if target.id == selection.target_id)
        if len(targets) != 1 or targets[0].client_id != selection.client_id:
            raise ConfigurationError("target_id", "target must belong to the Matrix client")
        destination = {key: value for key, value in targets[0].destination.items()}
    return MatrixOperationConfig(options, destination, config.network.proxy)
