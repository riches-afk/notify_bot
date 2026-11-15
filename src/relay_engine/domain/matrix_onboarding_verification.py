from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self

from relay_engine.domain.matrix_operations import MatrixDeviceReport

type MatrixSasDecision = Literal["confirm", "reject", "cancel"]
type MatrixVerificationPhase = Literal[
    "preparation", "request", "ready", "start", "accept", "key", "human_confirmation", "mac",
    "done",
]
type MatrixVerificationReason = Literal[
    "rejected", "canceled", "peer_canceled", "coverage_changed", "unsupported",
    "timeout", "protocol_canceled", "session_missing",
]


class MatrixVerificationCancelCode(StrEnum):
    USER = "m.user"
    TIMEOUT = "m.timeout"
    UNKNOWN_TRANSACTION = "m.unknown_transaction"
    UNKNOWN_METHOD = "m.unknown_method"
    UNEXPECTED_MESSAGE = "m.unexpected_message"
    KEY_MISMATCH = "m.key_mismatch"
    USER_MISMATCH = "m.user_mismatch"
    INVALID_MESSAGE = "m.invalid_message"
    MISMATCHED_COMMITMENT = "m.mismatched_commitment"
    MISMATCHED_SAS = "m.mismatched_sas"
    ACCEPTED = "m.accepted"

    @classmethod
    def from_native(cls, code: str) -> Self | None:
        try:
            return cls(code)
        except ValueError:
            return None


@dataclass(frozen=True, slots=True, repr=False)
class MatrixVerificationDevice:
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str


@dataclass(frozen=True, slots=True, repr=False)
class MatrixEmojiChallenge:
    device: MatrixVerificationDevice
    transaction_id: str
    emoji: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True, repr=False)
class MatrixVerificationReport:
    room_id: str
    devices: tuple[MatrixDeviceReport, ...]


@dataclass(slots=True)
class MatrixVerificationError(Exception):
    reason: MatrixVerificationReason
    phase: MatrixVerificationPhase | None = None
    origin: Literal["local", "peer"] | None = None
    cancel_code: MatrixVerificationCancelCode | None = None

    def __str__(self) -> str:
        diagnostic = (f"Verification [{self.reason}] phase={self.phase or 'unknown'} "
                      f"origin={self.origin or 'unknown'} cancel_code={self.cancel_code or 'none'}")
        if self.reason == "unsupported":
            return (diagnostic + "\nOnly to-device m.sas.v1 with seven emoji is supported. "
                    "QR and room verification are not supported.")
        return diagnostic
