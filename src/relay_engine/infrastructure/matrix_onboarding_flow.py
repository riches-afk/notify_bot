from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final, assert_never

from pydantic import ValidationError

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationCancelCode,
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationReady,
    MatrixVerificationRequest,
)
from relay_engine.infrastructure.matrix_onboarding_policy import _SasStart
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationCancel,
    KeyVerificationEvent,
    KeyVerificationKey,
    KeyVerificationMac,
    KeyVerificationStart,
    Sas,
    ToDeviceEvent,
    ToDeviceMessage,
)

if TYPE_CHECKING:
    from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient

type VerificationControl = (
    MatrixVerificationRequest | MatrixVerificationReady | MatrixVerificationDone
)
CONTROL_TYPES: Final[dict[str, type[VerificationControl]]] = {
    "m.key.verification.request": MatrixVerificationRequest,
    "m.key.verification.ready": MatrixVerificationReady,
    "m.key.verification.done": MatrixVerificationDone,
}


class MatrixVerificationFlow:
    def __init__(self, client: MatrixVerificationClient) -> None:
        self.client = client
        self.ready = asyncio.Event()
        self.done = asyncio.Event()
        self.selected: Sas | None = None
        self.frozen = False
        self.ignored_start: ToDeviceEvent | None = None

    def control(self, event: ToDeviceEvent) -> None:
        event_type = event.source.get("type")
        assert isinstance(event_type, str)
        try:
            content = CONTROL_TYPES[event_type].model_validate(event.source.get("content"))
        except ValidationError:
            raise MatrixVerificationError(
                "protocol_canceled", "done" if event_type == "m.key.verification.done" else "ready",
                "peer", MatrixVerificationCancelCode.INVALID_MESSAGE,
            ) from None
        peer = self.client.intended
        if (peer is None or event.sender != peer.user_id
                or content.transaction_id != self.client.transaction_id):
            raise MatrixSessionError("permanent")
        match content:
            case MatrixVerificationRequest():
                raise MatrixVerificationError(
                    "protocol_canceled", "ready", "peer",
                    MatrixVerificationCancelCode.UNEXPECTED_MESSAGE,
                )
            case MatrixVerificationReady():
                if content.from_device != peer.device_id:
                    raise MatrixSessionError("permanent")
                if "m.sas.v1" not in content.methods:
                    raise MatrixVerificationError(
                        "unsupported", "ready", "peer", MatrixVerificationCancelCode.UNKNOWN_METHOD,
                    )
                self.ready.set()
            case MatrixVerificationDone():
                sas = self.selected
                if (sas is None or sas.canceled or not sas.verified or not sas.sas_accepted
                        or self.client.key_verifications.get(sas.transaction_id) is not sas
                        or set(sas.verified_devices) != {peer.device_id}):
                    raise MatrixVerificationError(
                        "protocol_canceled", "done", "peer",
                        MatrixVerificationCancelCode.UNEXPECTED_MESSAGE,
                    )
                self.done.set()
            case unreachable:
                assert_never(unreachable)

    def admit(self, event: KeyVerificationEvent) -> bool:
        peer, transaction = self.client.intended, self.client.transaction_id
        if (peer is None or transaction is None or event.sender != peer.user_id
                or event.transaction_id != transaction):
            raise MatrixSessionError("permanent")
        match event:
            case KeyVerificationStart():
                try:
                    start = _SasStart.model_validate(event.source.get("content"))
                except ValidationError:
                    raise MatrixVerificationError(
                        "unsupported", "start", "peer", MatrixVerificationCancelCode.UNKNOWN_METHOD,
                    ) from None
                if start.from_device != peer.device_id or not self.ready.is_set():
                    raise MatrixSessionError("permanent")
                if "emoji" not in start.short_authentication_string:
                    raise MatrixVerificationError(
                        "unsupported", "start", "peer", MatrixVerificationCancelCode.UNKNOWN_METHOD,
                    )
                candidate = self.selected
                if candidate is None:
                    return True
                if candidate.we_started_it and (
                    self.client.user_id, self.client.device_id,
                ) < (peer.user_id, peer.device_id):
                    self.ignored_start = event
                    return False
                if self.frozen or not candidate.we_started_it:
                    raise MatrixSessionError("permanent")
                fresh = self.client._fresh
                if fresh is None:
                    raise MatrixSessionError("permanent")
                self.client._issuer().retire_unconfirmed_initiator(candidate, fresh)
                return True
            case KeyVerificationCancel():
                return True
            case KeyVerificationAccept():
                if self.selected is None or not self.selected.we_started_it:
                    raise MatrixSessionError("permanent")
            case KeyVerificationKey() | KeyVerificationMac():
                if self.selected is None:
                    raise MatrixSessionError("permanent")
            case KeyVerificationEvent():
                raise MatrixSessionError("permanent")
            case unreachable:
                assert_never(unreachable)
        self.frozen = True
        return True

    def outbound(self, message: ToDeviceMessage) -> None:
        match message.type:
            case "m.key.verification.request" | "m.key.verification.cancel":
                return
            case ("m.key.verification.start" | "m.key.verification.accept"
                  | "m.key.verification.key" | "m.key.verification.mac"
                  | "m.key.verification.done") as event_type:
                selected = self.selected
                if (selected is None or self.client.key_verifications.get(
                    selected.transaction_id,
                ) is not selected):
                    raise MatrixSessionError("permanent")
                match event_type:
                    case "m.key.verification.start":
                        if not selected.we_started_it or self.frozen:
                            raise MatrixSessionError("permanent")
                    case "m.key.verification.accept":
                        if selected.we_started_it:
                            raise MatrixSessionError("permanent")
                    case "m.key.verification.done":
                        if not selected.verified or not selected.sas_accepted or selected.canceled:
                            raise MatrixSessionError("permanent")
                    case "m.key.verification.key" | "m.key.verification.mac":
                        self.frozen = True
                    case unreachable:
                        assert_never(unreachable)
            case _:
                raise MatrixSessionError("permanent")
