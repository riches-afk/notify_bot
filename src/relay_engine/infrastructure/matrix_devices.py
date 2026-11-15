from typing import Final

from pydantic import JsonValue, ValidationError

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_crypto import verify_device_signature
from relay_engine.infrastructure.matrix_device_models import (
    DeviceKeyFields,
    DeviceKeysQuery,
    RoomDeviceKeysQuery,
    VerifiedMatrixDevice,
)

_ALGORITHMS: Final = frozenset({"m.olm.v1.curve25519-aes-sha2", "m.megolm.v1.aes-sha2"})


def parse_device_keys(
    response: JsonValue, requested_users: tuple[str, ...],
    *, allow_empty_users: bool = False,
) -> tuple[VerifiedMatrixDevice, ...]:
    """Reject partial/unexpected users; authenticate raw JSON before projecting device fields.

    Unless explicitly observing a full roster, each user must have a nonempty device map.
    Failures must be explicitly empty.
    Results follow request-user order and sorted device IDs. Input is never modified and can
    subsequently be passed intact to SDK receive. Pin, own-account and recipient policy are
    deliberately not evaluated here; a self-signature does not establish those forms of trust.
    """
    try:
        schema = RoomDeviceKeysQuery if allow_empty_users else DeviceKeysQuery
        query = schema.model_validate(response)
        if (
            query.failures or set(query.device_keys) != set(requested_users)
            or len(set(requested_users)) != len(requested_users)
        ):
            raise MatrixSessionError("permanent")
        devices: list[VerifiedMatrixDevice] = []
        for user_id in requested_users:
            for device_id, raw in sorted(query.device_keys[user_id].items()):
                ed25519, curve25519 = verify_device_signature(raw, user_id, device_id)
                fields = DeviceKeyFields.model_validate(raw)
                if (
                    fields.user_id != user_id or fields.device_id != device_id
                    or not _ALGORITHMS.issubset(fields.algorithms)
                ):
                    raise MatrixSessionError("permanent")
                devices.append(VerifiedMatrixDevice(user_id, device_id, ed25519, curve25519))
    except ValidationError:
        raise MatrixSessionError("permanent") from None
    return tuple(devices)
