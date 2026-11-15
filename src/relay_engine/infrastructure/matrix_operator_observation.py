from dataclasses import dataclass, field

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import (
    JoinedMembersResponse,
    RoomGetStateEventResponse,
    SyncResponse,
)
from relay_engine.infrastructure.matrix_query import (
    MatrixDeviceObservation,
    authenticate_connection,
    observe_devices,
    observe_own_device,
    require_own_identity,
    require_response,
)
from relay_engine.infrastructure.matrix_state import MatrixState
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


@dataclass(frozen=True, slots=True)
class MatrixRoomObservation(MatrixDeviceObservation):
    joined_users: tuple[str, ...] = field(repr=False)


async def observe_matrix_candidates(
    client: GuardedMatrixClient, state: MatrixState, connection: MatrixConnection,
    *, allow_empty_users: bool = False,
) -> MatrixRoomObservation:
    await authenticate_connection(client, connection)
    if not await observe_own_device(client, state.identity):
        raise MatrixSessionError("permanent")
    synced = require_response(await client.sync(timeout=0, full_state=True), SyncResponse)
    room_id = client.policy.room_id
    encryption = require_response(
        await client.room_get_state_event(room_id, "m.room.encryption"),
        RoomGetStateEventResponse,
    )
    if encryption.content.get("algorithm") != "m.megolm.v1.aes-sha2":
        raise MatrixSessionError("permanent")
    room = client.rooms.get(room_id)
    if room is None or not room.encrypted:
        raise MatrixSessionError("permanent")
    synced_users = {user for user, member in room.users.items() if not member.invited}
    joined = require_response(await client.joined_members(room_id), JoinedMembersResponse)
    users = tuple(sorted(member.user_id for member in joined.members))
    if connection.user_id not in users or set(users) != synced_users:
        raise MatrixSessionError("permanent")
    observed = await observe_devices(client, users, synced.next_batch,
                                     allow_empty_users=allow_empty_users)
    if not require_own_identity(observed.devices, state.identity):
        raise MatrixSessionError("permanent")
    return MatrixRoomObservation(observed.devices, observed.response, users)
