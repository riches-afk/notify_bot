from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from relay_engine.application.matrix_credentials import load_matrix_credentials
from relay_engine.clients.matrix_preparation import prepare_room
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_operations import (
    MatrixDeviceReport,
    MatrixDevicesReport,
    MatrixIdentityReport,
    MatrixOperationSelection,
    MatrixTrustProof,
    MatrixUntrustReport,
)
from relay_engine.domain.matrix_storage import MatrixStorageLayout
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
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.secrets import SecretResolver


@contextmanager
def _binding(config: MatrixOperationConfig) -> Iterator[tuple[MatrixOperatorSettings, str | None]]:
    matrix = config.config.matrix
    assert matrix is not None
    with open_matrix_root(MatrixStorageLayout(Path(matrix.base_path))) as root:
        root.require_active(config.client_id)
        context = load_matrix_credentials(
            config.config, client_ids=frozenset({config.client_id}),
        )[config.client_id]
        room = (prepare_room(config.destination, context.secrets)
                if config.destination is not None else None)
        root.check()
        yield MatrixOperatorSettings(context.options, context.ready.connection()), room
        root.check()


@contextmanager
def _network_binding(
    selection: MatrixOperationSelection,
) -> Iterator[tuple[MatrixOperatorSettings, str]]:
    config = read_matrix_operation_config(selection, validate_network=True)
    with _binding(config) as (settings, room):
        if room is None:
            raise ConfigurationError("target_id", "a configured Matrix target is required")
        yield replace(settings, proxy=resolve_proxy(config.proxy, SecretResolver())), room


async def provision_matrix(
    selection: MatrixOperationSelection, *, resume: bool = False,
) -> MatrixIdentityReport:
    with _network_binding(selection) as (settings, room):
        return await provision_matrix_identity(settings, room, resume=resume)


def inspect_matrix(selection: MatrixOperationSelection) -> MatrixIdentityReport:
    with _binding(read_matrix_operation_config(selection)) as (settings, _):
        return inspect_matrix_identity(settings)


async def matrix_devices(selection: MatrixOperationSelection) -> MatrixDevicesReport:
    with _network_binding(selection) as (settings, room):
        return await list_matrix_devices(settings, room)


async def trust_matrix(
    selection: MatrixOperationSelection, proof: MatrixTrustProof,
) -> MatrixDeviceReport:
    with _network_binding(selection) as (settings, room):
        return await trust_matrix_device(settings, room, proof)


def untrust_matrix(
    selection: MatrixOperationSelection, user_id: str, device_id: str,
) -> MatrixUntrustReport:
    with _binding(read_matrix_operation_config(selection)) as (settings, _):
        return untrust_matrix_device(settings, user_id, device_id)
