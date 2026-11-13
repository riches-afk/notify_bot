from dataclasses import replace

from relay_engine.clients.matrix_preparation import prepare_connection, prepare_room
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_operations import (
    MatrixDeviceReport,
    MatrixDevicesReport,
    MatrixIdentityReport,
    MatrixOperationSelection,
    MatrixTrustProof,
    MatrixUntrustReport,
)
from relay_engine.infrastructure.matrix_operation_config import (
    MatrixOperationConfig,
    read_matrix_operation_config,
)
from relay_engine.infrastructure.matrix_operations import list_matrix_devices, trust_matrix_device
from relay_engine.infrastructure.matrix_operator_local import (
    inspect_matrix_identity,
    untrust_matrix_device,
)
from relay_engine.infrastructure.matrix_operator_provision import provision_matrix_identity
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.secrets import SecretResolver


def _binding(config: MatrixOperationConfig) -> tuple[MatrixOperatorSettings, str | None]:
    secrets = SecretResolver()
    connection = prepare_connection(config.options, secrets)
    room = prepare_room(config.destination, secrets) if config.destination is not None else None
    return MatrixOperatorSettings(config.options, connection), room


def _network_binding(selection: MatrixOperationSelection) -> tuple[MatrixOperatorSettings, str]:
    config = read_matrix_operation_config(selection, validate_network=True)
    settings, room = _binding(config)
    if room is None:
        raise ConfigurationError("target_id", "a configured Matrix target is required")
    return replace(settings, proxy=resolve_proxy(config.proxy, SecretResolver())), room


async def provision_matrix(
    selection: MatrixOperationSelection, *, resume: bool = False,
) -> MatrixIdentityReport:
    settings, room = _network_binding(selection)
    return await provision_matrix_identity(settings, room, resume=resume)


def inspect_matrix(selection: MatrixOperationSelection) -> MatrixIdentityReport:
    settings, _ = _binding(read_matrix_operation_config(selection))
    return inspect_matrix_identity(settings)


async def matrix_devices(selection: MatrixOperationSelection) -> MatrixDevicesReport:
    settings, room = _network_binding(selection)
    return await list_matrix_devices(settings, room)


async def trust_matrix(
    selection: MatrixOperationSelection, proof: MatrixTrustProof,
) -> MatrixDeviceReport:
    settings, room = _network_binding(selection)
    return await trust_matrix_device(settings, room, proof)


def untrust_matrix(
    selection: MatrixOperationSelection, user_id: str, device_id: str,
) -> MatrixUntrustReport:
    settings, _ = _binding(read_matrix_operation_config(selection))
    return untrust_matrix_device(settings, user_id, device_id)
