from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import ErrorResponse, ToDeviceResponse
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_query import observe_devices
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    KeyVerificationMac,
    KeyVerificationStart,
    Sas,
    SasClient,
    SyncResponse,
    ToDeviceEvent,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt, SasProofIssuer
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


class OnboardingSasClient(GuardedMatrixClient, SasClient):
    def __init__(self, settings: MatrixTransportConfig, policy: MatrixTransportPolicy) -> None:
        super().__init__(settings, policy)
        self._sas_proofs: SasProofIssuer | None = None
        self._fresh: tuple[VerifiedMatrixDevice, ...] | None = None
        self._confirmation: tuple[str, tuple[VerifiedMatrixDevice, ...]] | None = None
        self._syncing = False

    def enable_sas_proofs(self) -> None:
        if self._sas_proofs is not None:
            raise MatrixSessionError("permanent")
        self._sas_proofs = SasProofIssuer(self)

    def _issuer(self) -> SasProofIssuer:
        if self._sas_proofs is None:
            raise MatrixSessionError("permanent")
        self._sas_proofs.check_binding()
        return self._sas_proofs

    async def _refresh(self, users: tuple[str, ...]) -> tuple[VerifiedMatrixDevice, ...]:
        issuer = self._issuer()
        observed = await observe_devices(self, users)
        issuer.check_binding()
        return observed.devices

    async def initiate_sas(
        self, peer: VerifiedMatrixDevice, *, transaction_id: str | None = None,
    ) -> ToDeviceMessage:
        """Capture a fresh peer-bound native SAS proof before returning its unsent Start."""
        issuer = self._issuer()
        device = self.device_store[peer.user_id].get(peer.device_id)
        fresh = await self._refresh((peer.user_id,))
        if (
            peer not in fresh or device is None or device.deleted
            or self.device_store[peer.user_id].get(peer.device_id) is not device
            or VerifiedMatrixDevice(device.user_id, device.id, device.ed25519,
                                    device.curve25519) != peer
        ):
            raise MatrixSessionError("permanent")
        with matrix_logging_scope():
            if transaction_id is None:
                start = self.create_key_verification(device)
            else:
                issuer.check_available(transaction_id)
                sas = Sas(self.user_id, self.device_id, issuer.identity.ed25519,
                          device, transaction_id=transaction_id)
                self.key_verifications[transaction_id] = sas
                start = sas.start_verification()
        transaction = start.content["transaction_id"]
        if not isinstance(transaction, str):
            raise MatrixSessionError("permanent")
        issuer.capture(transaction, fresh)
        return start

    async def sas_prompt(self, transaction_id: str) -> SasPrompt:
        issuer = self._issuer()
        sas = self.key_verifications.get(transaction_id)
        if sas is None:
            raise MatrixSessionError("permanent")
        fresh = await self._refresh((sas.other_olm_device.user_id,))
        return issuer.prompt(transaction_id, fresh)

    async def confirm_sas(self, prompt: SasPrompt) -> ToDeviceMessage:
        """Record an affirmative answer to this exact prompt; return the native MAC to send."""
        issuer = self._issuer()
        fresh = await self._refresh((prompt.peer.user_id,))
        issuer.affirm(prompt, fresh)
        if self._confirmation is not None:
            raise MatrixSessionError("permanent")
        self._confirmation = (prompt.transaction_id, fresh)
        try:
            with matrix_logging_scope():
                return self.confirm_key_verification(prompt.transaction_id)
        finally:
            self._confirmation = None

    def confirm_key_verification(self, transaction_id: str) -> ToDeviceMessage:
        confirmation = self._confirmation
        if confirmation is None or confirmation[0] != transaction_id:
            raise MatrixSessionError("permanent")
        with self._issuer().scope(transaction_id, confirmation[1], operation="confirm"):
            return super().confirm_key_verification(transaction_id)

    async def send_sas_confirmation(
        self, prompt: SasPrompt, request_id: str,
    ) -> ToDeviceResponse | ErrorResponse:
        issuer = self._issuer()
        fresh = await self._refresh((prompt.peer.user_id,))
        issuer.affirm(prompt, fresh)
        if self._confirmation is not None:
            raise MatrixSessionError("permanent")
        self._confirmation = (prompt.transaction_id, fresh)
        try:
            with matrix_logging_scope():
                return await self.confirm_short_auth_string(prompt.transaction_id, tx_id=request_id)
        finally:
            self._confirmation = None

    async def _handle_sync(self, response: SyncResponse) -> None:
        if self._syncing:
            raise MatrixSessionError("permanent")
        self._syncing = True
        try:
            events = tuple(event for event in response.to_device_events
                           if isinstance(event, KeyVerificationEvent))
            before = tuple((event.transaction_id, self.key_verifications.get(event.transaction_id))
                           for event in events)
            if events:
                self._fresh = await self._refresh(tuple(sorted({event.sender for event in events})))
                if any(self.key_verifications.get(key) is not sas for key, sas in before):
                    raise MatrixSessionError("permanent")
            with matrix_logging_scope():
                await super()._handle_sync(response)
        finally:
            self._fresh = None
            self._syncing = False

    def _handle_decrypt_to_device(self, to_device_event: ToDeviceEvent) -> ToDeviceEvent | None:
        fresh = self._fresh
        if isinstance(to_device_event, (KeyVerificationStart, KeyVerificationMac)):
            if fresh is None:
                raise MatrixSessionError("permanent")
            issuer = self._issuer()
            if isinstance(to_device_event, KeyVerificationMac):
                sas = self.key_verifications.get(to_device_event.transaction_id)
                if sas is None or sas.other_olm_device.user_id != to_device_event.sender:
                    raise MatrixSessionError("permanent")
                with issuer.scope(to_device_event.transaction_id, fresh, operation="mac"):
                    return super()._handle_decrypt_to_device(to_device_event)
            result = super()._handle_decrypt_to_device(to_device_event)
            issuer.capture(to_device_event.transaction_id, fresh)
            return result
        return super()._handle_decrypt_to_device(to_device_event)
