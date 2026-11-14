from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_onboarding_transport import MatrixOnboardingClient
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    KeyVerificationStart,
    ToDeviceEvent,
)
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient


class MatrixVerificationClient(OnboardingSasClient, MatrixOnboardingClient):
    intended: VerifiedMatrixDevice | None = None
    transaction_id: str | None = None

    def _handle_decrypt_to_device(self, to_device_event: ToDeviceEvent) -> ToDeviceEvent | None:
        if to_device_event.source.get("type") in (
            "m.key.verification.request", "m.key.verification.ready", "m.key.verification.done",
        ):
            raise MatrixVerificationError("unsupported")
        if isinstance(to_device_event, KeyVerificationEvent):
            peer = self.intended
            if peer is None:
                return None
            if to_device_event.sender != peer.user_id:
                raise MatrixSessionError("permanent")
            if isinstance(to_device_event, KeyVerificationStart):
                if (self.transaction_id is not None
                        or to_device_event.from_device != peer.device_id
                        or to_device_event.transaction_id in self.key_verifications):
                    raise MatrixSessionError("permanent")
                self.transaction_id = to_device_event.transaction_id
            elif to_device_event.transaction_id != self.transaction_id:
                raise MatrixSessionError("permanent")
        return super()._handle_decrypt_to_device(to_device_event)
