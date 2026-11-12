from pathlib import Path
from typing import assert_never

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import (
    MatrixDeviceReport,
    MatrixDevicesReport,
    MatrixPinState,
    MatrixSdkTrust,
    MatrixTrustProof,
)
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_operator_observation import observe_matrix_candidates
from relay_engine.infrastructure.matrix_operator_resources import (
    MatrixOperatorSettings,
    operator_client,
    operator_deadline,
)
from relay_engine.infrastructure.matrix_state import MatrixState, open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice, TrustState
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


def device_report(
    device: VerifiedMatrixDevice, state: MatrixState, client: GuardedMatrixClient,
) -> MatrixDeviceReport:
    store = state.attach_store()
    pin = store.read_pin(device.user_id, device.device_id)
    pin_state: MatrixPinState
    if pin is None:
        pin_state = "absent"
    elif pin.revoked:
        pin_state = "revoked"
    elif (pin.ed25519, pin.curve25519) != (device.ed25519, device.curve25519):
        pin_state = "changed"
    else:
        pin_state = "active"
    cached = client.device_store[device.user_id].get(device.device_id)
    sdk_state: MatrixSdkTrust
    if cached is None:
        sdk_state = "absent"
    elif (cached.ed25519, cached.curve25519) != (device.ed25519, device.curve25519):
        sdk_state = "changed"
    elif cached.deleted:
        sdk_state = "deleted"
    else:
        match cached.trust_state:
            case TrustState.unset:
                sdk_state = "unset"
            case TrustState.verified:
                sdk_state = "verified"
            case TrustState.ignored:
                sdk_state = "ignored"
            case TrustState.blacklisted:
                sdk_state = "blacklisted"
            case unreachable:
                assert_never(unreachable)
    return MatrixDeviceReport(
        device.user_id, device.device_id, device.ed25519, device.curve25519,
        pin_state, sdk_state,
        pin_state == "active" and sdk_state == "verified" and cached is not None
        and store.is_device_verified(cached),
    )


async def list_matrix_devices(
    settings: MatrixOperatorSettings, room_id: str,
) -> MatrixDevicesReport:
    with matrix_logging_scope():
        async with operator_deadline(settings.options.timeout_seconds):
            state = open_matrix_state(settings.connection, Path(settings.options.crypto_store_path))
            async with operator_client(settings, room_id, state) as client:
                observed = await observe_matrix_candidates(client, state, settings.connection)
                return MatrixDevicesReport(tuple(device_report(device, state, client)
                                                 for device in observed.devices))


async def trust_matrix_device(
    settings: MatrixOperatorSettings, room_id: str, proof: MatrixTrustProof,
) -> MatrixDeviceReport:
    with matrix_logging_scope():
        async with operator_deadline(settings.options.timeout_seconds):
            state = open_matrix_state(settings.connection, Path(settings.options.crypto_store_path))
            async with operator_client(settings, room_id, state) as client:
                observed = await observe_matrix_candidates(client, state, settings.connection)
                for device in observed.devices:
                    if (device.user_id, device.device_id) == (proof.user_id, proof.device_id):
                        if (device.ed25519, device.curve25519) != (proof.ed25519, proof.curve25519):
                            raise MatrixSessionError("permanent")
                        if (device.user_id, device.device_id) == (
                            settings.connection.user_id, settings.connection.device_id,
                        ):
                            raise MatrixSessionError("permanent")
                        fresh = OlmDevice(device.user_id, device.device_id, {
                            "ed25519": device.ed25519, "curve25519": device.curve25519,
                        })
                        state.attach_store().pin_device(fresh)
                        return MatrixDeviceReport(
                            device.user_id, device.device_id, device.ed25519, device.curve25519,
                            "active", "verified", True,
                        )
                raise MatrixSessionError("permanent")
