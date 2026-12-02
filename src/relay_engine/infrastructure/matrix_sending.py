from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from vodozemac import (
    Curve25519PublicKey,
    KeyException,
    SessionCreationException,
    SignatureException,
)

from relay_engine.domain.matrix import MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import (
    Api,
    KeysClaimResponse,
    RoomSendResponse,
    ShareGroupSessionResponse,
)
from relay_engine.infrastructure.matrix_preparation import PreparedMatrixRoom
from relay_engine.infrastructure.matrix_query import read_matrix_json, require_response
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient
from relay_engine.infrastructure.matrix_transport_policy import MatrixRoomPermit, MatrixSharePermit


@dataclass(slots=True)
class MatrixSendProgress:
    room_entered: bool = False


class _ClaimKey(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)
    key: str = Field(min_length=1, repr=False)
    signatures: dict[str, dict[str, str]] = Field(repr=False)


class _Claim(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)
    one_time_keys: dict[str, Annotated[dict[str, Annotated[
        dict[str, _ClaimKey], Field(min_length=1, max_length=1),
    ]], Field(min_length=1)]] = Field(repr=False)
    failures: dict[str, JsonValue] = Field(repr=False)


async def share_matrix_room(client: GuardedMatrixClient, prepared: PreparedMatrixRoom) -> str:
    olm = prepared.olm
    expected = frozenset((device.user_id, device.device_id) for device in prepared.recipients)
    missing: dict[str, list[str]] = {}
    for device in prepared.recipients:
        if olm.session_store.get(device.curve25519) is None:
            missing.setdefault(device.user_id, []).append(device.device_id)
    if missing:
        method, path, body = Api.keys_claim(client.access_token, missing)
        transport = await client.send(method, path, body)
        try:
            claimed = _Claim.model_validate(await read_matrix_json(transport))
        except ValidationError:
            raise MatrixSessionError("permanent") from None
        pairs = {(user, device) for user, devices in claimed.one_time_keys.items()
                 for device in devices}
        requested = {(user, device) for user, devices in missing.items() for device in devices}
        if claimed.failures or pairs != requested:
            raise MatrixSessionError("permanent")
        for devices in claimed.one_time_keys.values():
            for keys in devices.values():
                for key_id, key in keys.items():
                    if not key_id.startswith("signed_curve25519:"):
                        raise MatrixSessionError("permanent")
                    try:
                        Curve25519PublicKey.from_base64(key.key)
                    except KeyException:
                        raise MatrixSessionError("permanent") from None
        response = require_response(
            await client.create_matrix_response(KeysClaimResponse, transport), KeysClaimResponse,
        )
        try:
            await client.receive_response(response)
        except (KeyException, SessionCreationException, SignatureException):
            raise MatrixSessionError("permanent") from None
    if any(olm.session_store.get(device.curve25519) is None for device in prepared.recipients):
        raise MatrixSessionError("permanent")
    room_id = client.policy.room_id
    olm.create_outbound_group_session(room_id)
    group = olm.outbound_group_sessions[room_id]
    client.policy.arm_sharing(MatrixSharePermit(expected, olm.account.identity_keys["curve25519"]))
    acknowledged: set[tuple[str, str]] = set()
    for index, (sharing, content) in enumerate(olm.share_group_session_parallel(
        room_id, list(prepared.users),
    )):
        if not sharing or not sharing.issubset(expected) or acknowledged.intersection(sharing):
            raise MatrixSessionError("permanent")
        olm.save_account()
        transaction = "key-" + sha256(f"{group.id}:{index}".encode()).hexdigest()
        method, path, body = Api.to_device(
            client.access_token, "m.room.encrypted", content, transaction,
        )
        transport = await client.send(method, path, body)
        shared = require_response(await client.create_matrix_response(
            ShareGroupSessionResponse, transport, (room_id, sharing),
        ), ShareGroupSessionResponse)
        if shared.users_shared_with != sharing:
            raise MatrixSessionError("permanent")
        await client.receive_response(shared)
        acknowledged.update(shared.users_shared_with)
    if acknowledged != expected:
        raise MatrixSessionError("permanent")
    group.shared = True
    client.policy.disarm()
    return group.id


async def send_matrix_message(
    client: GuardedMatrixClient, message: MatrixMessage, progress: MatrixSendProgress,
) -> MatrixReceipt:
    olm = client.olm
    assert olm is not None
    group = olm.outbound_group_sessions[message.room_id]
    message_content: dict[str, JsonValue] = {"msgtype": "m.text", "body": message.body}
    if message.formatted_body is not None:
        message_content.update({
            "format": "org.matrix.custom.html", "formatted_body": message.formatted_body,
        })
    event_type, content = client.encrypt(
        message.room_id, "m.room.message", message_content,
    )
    if event_type != "m.room.encrypted" or content.get("session_id") != group.id:
        raise MatrixSessionError("permanent")
    olm.save_account()
    client.policy.arm_room(MatrixRoomPermit(
        message.room_id, message.transaction_id, group.id,
        olm.account.identity_keys["curve25519"], client.device_id,
    ))
    method, path, body = Api.room_send(
        client.access_token, message.room_id, event_type, content, message.transaction_id,
    )
    progress.room_entered = True
    try:
        transport = await client.send(method, path, body)
    except MatrixSessionError as error:
        if error.category == "transient":
            raise MatrixSessionError("unknown") from None
        raise
    response = await client.create_matrix_response(RoomSendResponse, transport, (message.room_id,))
    if not isinstance(response, RoomSendResponse) or not response.event_id.strip():
        raise MatrixSessionError("unknown")
    await client.receive_response(response)
    return MatrixReceipt(response.event_id)
