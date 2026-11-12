from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

type MatrixPinState = Literal["absent", "active", "revoked", "changed"]
type MatrixSdkTrust = Literal[
    "absent", "unset", "verified", "ignored", "blacklisted", "deleted", "changed",
]


@dataclass(frozen=True, slots=True)
class MatrixOperationSelection:
    config_path: Path = field(repr=False)
    client_id: str
    target_id: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class MatrixTrustProof:
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str


@dataclass(frozen=True, slots=True)
class MatrixIdentityReport:
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str
    state: Literal["shared", "unshared"]


@dataclass(frozen=True, slots=True)
class MatrixDeviceReport:
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str
    pin: MatrixPinState
    sdk_trust: MatrixSdkTrust
    authorized: bool


@dataclass(frozen=True, slots=True)
class MatrixDevicesReport:
    devices: tuple[MatrixDeviceReport, ...]


@dataclass(frozen=True, slots=True)
class MatrixUntrustReport:
    user_id: str
    device_id: str
    result: Literal["revoked"] = "revoked"
