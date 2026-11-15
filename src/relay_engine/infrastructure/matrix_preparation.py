from dataclasses import dataclass, field

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import (
    JoinedMembersResponse,
    KeysUploadResponse,
    Olm,
    RoomGetStateEventResponse,
    SyncResponse,
)
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_query import (
    authenticate_connection,
    observe_devices,
    observe_own_device,
    require_own_identity,
    require_response,
)
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    read_room_tofu,
    require_room_tofu,
)
from relay_engine.infrastructure.matrix_state import MatrixState
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


@dataclass(frozen=True, slots=True)
class PreparedMatrixRoom:
    users: tuple[str, ...] = field(repr=False)
    recipients: tuple[VerifiedMatrixDevice, ...] = field(repr=False)
    olm: Olm = field(repr=False)


async def prepare_matrix_room(
    client: GuardedMatrixClient, state: MatrixState, connection: MatrixConnection,
    *, required: bool = False,
) -> PreparedMatrixRoom:
    room_id = client.policy.room_id
    store = state.attach_store()
    baseline = read_room_tofu(store, room_id)
    if required and baseline is None:
        raise MatrixSessionError("permanent")
    await authenticate_connection(client, connection)
    olm = client.olm
    assert olm is not None
    present = await observe_own_device(client, state.identity)
    if not present and olm.account.shared:
        raise MatrixSessionError("permanent")
    synced = require_response(await client.sync(timeout=0, full_state=True), SyncResponse)
    if client.should_upload_keys:
        require_response(await client.keys_upload(), KeysUploadResponse)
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
    observed = (await observe_devices(client, users, synced.next_batch)
                if baseline is None else await observe_devices(
                    client, users, synced.next_batch, allow_empty_users=True,
                ))
    if not require_own_identity(observed.devices, state.identity):
        raise MatrixSessionError("permanent")
    recipients = tuple(device for device in observed.devices if (
        device.user_id, device.device_id,
    ) != (connection.user_id, connection.device_id))
    if not recipients:
        raise MatrixSessionError("permanent")
    require_room_tofu(store, RoomTofuBaseline(room_id, users, recipients), required=required)
    for device in recipients:
        pin = store.read_pin(device.user_id, device.device_id)
        if pin is None or pin.revoked or (pin.ed25519, pin.curve25519) != (
            device.ed25519, device.curve25519,
        ):
            raise MatrixSessionError("permanent")
    await client.receive_response(observed.response)
    for device in recipients:
        cached = client.device_store[device.user_id].get(device.device_id)
        if cached is None or cached.deleted or cached.ignored or cached.blacklisted or (
            cached.ed25519, cached.curve25519,
        ) != (device.ed25519, device.curve25519) or not (
            cached.verified and store.is_device_verified(cached)
        ):
            raise MatrixSessionError("permanent")
    return PreparedMatrixRoom(users, recipients, olm)
