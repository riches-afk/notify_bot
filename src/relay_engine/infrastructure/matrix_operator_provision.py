from pathlib import Path

from pydantic import ValidationError

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixIdentityReport
from relay_engine.infrastructure.matrix_api import KeysUploadResponse
from relay_engine.infrastructure.matrix_devices import parse_device_keys
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_operator_resources import (
    MatrixOperatorSettings,
    operator_client,
    operator_deadline,
)
from relay_engine.infrastructure.matrix_query import (
    OwnKeysQuery,
    authenticate_connection,
    observe_own_device,
    query_device_keys,
    read_matrix_json,
    require_response,
)
from relay_engine.infrastructure.matrix_state import (
    create_matrix_state,
    open_matrix_state,
)
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


async def require_remote_absence(client: GuardedMatrixClient, user_id: str) -> None:
    transport = await query_device_keys(client, (user_id,))
    raw = await read_matrix_json(transport)
    try:
        query = OwnKeysQuery.model_validate(raw)
    except ValidationError:
        raise MatrixSessionError("permanent") from None
    if query.failures or set(query.device_keys) != {user_id}:
        raise MatrixSessionError("permanent")
    if query.device_keys[user_id]:
        devices = parse_device_keys(raw, (user_id,))
        if any(device.device_id == client.device_id for device in devices):
            raise MatrixSessionError("permanent")


async def provision_matrix_identity(
    settings: MatrixOperatorSettings, room_id: str, *, resume: bool = False,
) -> MatrixIdentityReport:
    with matrix_logging_scope():
        async with operator_deadline(settings.options.timeout_seconds):
            if resume:
                state = open_matrix_state(settings.connection,
                                          Path(settings.options.crypto_store_path))
            else:
                async with operator_client(settings, room_id) as bootstrap:
                    await authenticate_connection(bootstrap, settings.connection)
                    await require_remote_absence(bootstrap, settings.connection.user_id)
                state = create_matrix_state(settings.connection,
                                            Path(settings.options.crypto_store_path))
            async with operator_client(settings, room_id, state) as client:
                await authenticate_connection(client, settings.connection)
                present = await observe_own_device(client, state.identity)
                olm = client.olm
                assert olm is not None
                if not present and olm.account.shared:
                    raise MatrixSessionError("permanent")
                if client.should_upload_keys:
                    require_response(await client.keys_upload(), KeysUploadResponse)
                identity = state.identity
                return MatrixIdentityReport(
                    identity.user_id, identity.device_id, identity.ed25519, identity.curve25519,
                    "shared" if olm.account.shared else "unshared",
                )
