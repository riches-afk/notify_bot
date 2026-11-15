from dataclasses import dataclass, field
from typing import Final

from aiohttp import ClientResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import (
    Api,
    KeysQueryResponse,
    Response,
    WhoamiResponse,
)
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_devices import parse_device_keys
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_store import LocalIdentity
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient

_JSON: Final = TypeAdapter(JsonValue)


class OwnKeysQuery(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)
    device_keys: dict[str, dict[str, dict[str, JsonValue]]] = Field(repr=False)
    failures: dict[str, JsonValue] = Field(repr=False)


@dataclass(frozen=True, slots=True)
class MatrixDeviceObservation:
    """Authenticated candidates only; observing never grants trust or updates the SDK cache."""

    devices: tuple[VerifiedMatrixDevice, ...] = field(repr=False)
    response: KeysQueryResponse = field(repr=False)


def require_response[Result: Response](response: Response, expected: type[Result]) -> Result:
    if not isinstance(response, expected):
        raise MatrixSessionError("permanent")
    return response


async def read_matrix_json(response: ClientResponse) -> JsonValue:
    try:
        return _JSON.validate_json(await response.read(), strict=True)
    except ValidationError:
        raise MatrixSessionError("permanent") from None


async def query_device_keys(
    client: GuardedMatrixClient, users: tuple[str, ...], token: str | None = None,
) -> ClientResponse:
    method, path, body = Api.keys_query(client.access_token, users, token=token)
    return await client.send(method, path, body)


async def observe_devices(
    client: GuardedMatrixClient, users: tuple[str, ...], token: str | None = None,
    *, allow_empty_users: bool = False,
) -> MatrixDeviceObservation:
    """Fetch and authenticate the original signed body, without applying pin authorization."""
    with matrix_logging_scope():
        transport = await query_device_keys(client, users, token)
        devices = parse_device_keys(await read_matrix_json(transport), users,
                                    allow_empty_users=allow_empty_users)
        response = require_response(
            await client.create_matrix_response(KeysQueryResponse, transport), KeysQueryResponse,
        )
        return MatrixDeviceObservation(devices, response)


def require_own_identity(
    devices: tuple[VerifiedMatrixDevice, ...], identity: LocalIdentity,
) -> bool:
    for device in devices:
        if (device.user_id, device.device_id) == (identity.user_id, identity.device_id):
            if (device.ed25519, device.curve25519) != (identity.ed25519, identity.curve25519):
                raise MatrixSessionError("permanent")
            return True
    return False


async def observe_own_device(client: GuardedMatrixClient, identity: LocalIdentity) -> bool:
    """Authorize remote absence only for an already validated local identity, before upload."""
    with matrix_logging_scope():
        transport = await query_device_keys(client, (identity.user_id,))
        raw = await read_matrix_json(transport)
        try:
            query = OwnKeysQuery.model_validate(raw)
        except ValidationError:
            raise MatrixSessionError("permanent") from None
        if query.failures or set(query.device_keys) != {identity.user_id}:
            raise MatrixSessionError("permanent")
        if not query.device_keys[identity.user_id]:
            return False
        return require_own_identity(parse_device_keys(raw, (identity.user_id,)), identity)


async def authenticate_connection(
    client: GuardedMatrixClient, connection: MatrixConnection,
) -> None:
    with matrix_logging_scope():
        response = require_response(await client.whoami(), WhoamiResponse)
        if (response.user_id, response.device_id) != (connection.user_id, connection.device_id):
            raise MatrixSessionError("permanent")
