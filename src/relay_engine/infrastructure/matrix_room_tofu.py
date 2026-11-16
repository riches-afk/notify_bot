import json
from dataclasses import dataclass, field
from typing import Final, assert_never

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_room_schema import matrix_schema_version
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from relay_engine.infrastructure.matrix_store_api import OlmDevice

_USERS: Final = TypeAdapter(tuple[str, ...])
_DEVICES: Final = TypeAdapter(tuple[tuple[str, str, str, str], ...])


@dataclass(frozen=True, slots=True)
class RoomTofuBaseline:
    room_id: str = field(repr=False)
    joined_users: tuple[str, ...] = field(repr=False)
    devices: tuple[VerifiedMatrixDevice, ...] = field(repr=False)


def _device_values(device: VerifiedMatrixDevice) -> tuple[str, str, str, str]:
    return device.user_id, device.device_id, device.ed25519, device.curve25519


def _canonical_baseline(store: GuardedMatrixStore, baseline: RoomTofuBaseline) -> RoomTofuBaseline:
    users = tuple(sorted(set(baseline.joined_users)))
    devices = tuple(sorted(set(baseline.devices), key=_device_values))
    identity = store.binding.identity
    if not baseline.room_id or not users or not devices or identity.user_id not in users:
        raise MatrixSessionError("permanent")
    if any(not user for user in users) or len({
        (device.user_id, device.device_id) for device in devices
    }) != len(devices):
        raise MatrixSessionError("permanent")
    for device in devices:
        if (device.user_id not in users or not all(_device_values(device))
            or (device.user_id, device.device_id) == (identity.user_id, identity.device_id)):
            raise MatrixSessionError("permanent")
    return RoomTofuBaseline(baseline.room_id, users, devices)


def _encode(baseline: RoomTofuBaseline) -> tuple[str, str]:
    return (
        json.dumps(baseline.joined_users, separators=(",", ":")),
        json.dumps([_device_values(device) for device in baseline.devices], separators=(",", ":")),
    )


def read_room_tofu(store: GuardedMatrixStore, room_id: str) -> RoomTofuBaseline | None:
    database = store._connection()
    if matrix_schema_version(database) == 1:
        return None
    row = database.execute(
        "SELECT version,joined_users_json,devices_json FROM relay_matrix_room_tofu WHERE room_id=?",
        (room_id,),
    ).fetchone()
    if row is None:
        return None
    if row[0] != 1:
        raise MatrixSessionError("permanent")
    try:
        users = _USERS.validate_json(row[1], strict=True)
        devices = tuple(VerifiedMatrixDevice(*values)
                        for values in _DEVICES.validate_json(row[2], strict=True))
    except ValidationError:
        raise MatrixSessionError("permanent") from None
    baseline = _canonical_baseline(store, RoomTofuBaseline(room_id, users, devices))
    if _encode(baseline) != (row[1], row[2]):
        raise MatrixSessionError("permanent")
    return baseline


def require_sas_store(store: GuardedMatrixStore) -> None:
    database = store._connection()
    match matrix_schema_version(database):
        case 1:
            return
        case 2:
            row = database.execute("SELECT 1 FROM relay_matrix_room_tofu LIMIT 1").fetchone()
            if row is not None:
                raise MatrixSessionError("permanent")
        case unreachable:
            assert_never(unreachable)


@matrix_logging_scope()
def initialize_room_tofu(store: GuardedMatrixStore, baseline: RoomTofuBaseline) -> None:
    database = store._connection()
    with store.database.atomic("IMMEDIATE"):
        if matrix_schema_version(database) != 2:
            raise MatrixSessionError("permanent")
        canonical = _canonical_baseline(store, baseline)
        if read_room_tofu(store, canonical.room_id) is not None:
            raise MatrixSessionError("permanent")
        stored_devices = store.load_device_keys()
        for device in canonical.devices:
            keys = (device.ed25519, device.curve25519)
            pin = store.read_pin(device.user_id, device.device_id)
            if pin is not None and (pin.revoked or (pin.ed25519, pin.curve25519) != keys):
                raise MatrixSessionError("permanent")
            stored = stored_devices[device.user_id].get(device.device_id)
            if stored is not None and (
                stored.deleted or stored.ignored or stored.blacklisted
                or (stored.keys.get("ed25519"), stored.keys.get("curve25519")) != keys
            ):
                raise MatrixSessionError("permanent")
        for device in canonical.devices:
            store.pin_device(OlmDevice(device.user_id, device.device_id, {
                "ed25519": device.ed25519, "curve25519": device.curve25519,
            }))
        users_json, devices_json = _encode(canonical)
        database.execute("INSERT INTO relay_matrix_room_tofu VALUES(?,1,?,?)",
                         (canonical.room_id, users_json, devices_json))


def require_room_tofu(
    store: GuardedMatrixStore, baseline: RoomTofuBaseline, *, required: bool = False,
) -> None:
    stored = read_room_tofu(store, baseline.room_id)
    if stored is None:
        if required:
            raise MatrixSessionError("permanent")
        return
    if stored != _canonical_baseline(store, baseline):
        raise MatrixSessionError("permanent")
