from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_onboarding_flow import CONTROL_TYPES, MatrixVerificationFlow
from relay_engine.infrastructure.matrix_onboarding_transport import MatrixOnboardingClient
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    KeyVerificationStart,
    SyncResponse,
    ToDeviceEvent,
)
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient


class MatrixVerificationClient(OnboardingSasClient, MatrixOnboardingClient):
    intended: VerifiedMatrixDevice | None = None
    transaction_id: str | None = None
    expired_verification: ToDeviceEvent | None = None
    flow: MatrixVerificationFlow | None = None

    async def _on_expired_verifications(self, event: ToDeviceEvent) -> None:
        self.expired_verification = event
        try:
            await super()._on_expired_verifications(event)
        finally:
            self.expired_verification = None

    async def _handle_sync(self, response: SyncResponse) -> None:
        if self.intended is None:
            response.to_device_events = [event for event in response.to_device_events
                                         if not isinstance(event, KeyVerificationEvent)
                                         and event.source.get("type") not in CONTROL_TYPES]
        await super()._handle_sync(response)

    def _handle_decrypt_to_device(self, to_device_event: ToDeviceEvent) -> ToDeviceEvent | None:
        flow = self.flow
        if to_device_event.source.get("type") in CONTROL_TYPES:
            if flow is not None:
                flow.control(to_device_event)
            return None
        if isinstance(to_device_event, KeyVerificationEvent):
            peer = self.intended
            if peer is None:
                return None
            if flow is None:
                raise MatrixSessionError("permanent")
            if not flow.admit(to_device_event):
                return None
            result = super()._handle_decrypt_to_device(to_device_event)
            if isinstance(to_device_event, KeyVerificationStart):
                flow.selected = self.key_verifications[to_device_event.transaction_id]
            return result
        return super()._handle_decrypt_to_device(to_device_event)
