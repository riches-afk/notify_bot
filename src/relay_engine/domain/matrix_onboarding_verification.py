from dataclasses import dataclass
from typing import Literal

from relay_engine.domain.matrix_operations import MatrixDeviceReport

type MatrixSasDecision = Literal["confirm", "reject", "cancel"]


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
    reason: Literal["rejected", "canceled", "peer_canceled", "coverage_changed", "unsupported"]

    def __str__(self) -> str:
        if self.reason == "unsupported":
            return ("Matrix verification requires peer-initiated direct-start emoji SAS; "
                    "request/ready/done verification is not supported by this SDK. "
                    "Use a client supporting direct-start SAS.")
        return f"Matrix verification failed: {self.reason}"
