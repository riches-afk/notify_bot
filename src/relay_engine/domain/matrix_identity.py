from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from relay_engine.domain.matrix_onboarding import MatrixOnboardingTrustMode
from relay_engine.domain.matrix_storage import MatrixClientId


@dataclass(frozen=True, slots=True)
class MatrixIdentityRegistration:
    config_path: Path = field(repr=False)
    target_id: str | None = None
    trust_mode: MatrixOnboardingTrustMode | None = None


@dataclass(frozen=True, slots=True)
class MatrixIdentityResume:
    config_path: Path = field(repr=False)
    client_id: MatrixClientId
    trust_mode: MatrixOnboardingTrustMode | None = None


@dataclass(frozen=True, slots=True)
class MatrixIdentity:
    client_id: MatrixClientId
    target_id: str


@dataclass(slots=True)
class MatrixIdentityError(Exception):
    client_id: MatrixClientId
    target_id: str | None
    reason: Literal["binding", "unreserved", "publication"]

    def __str__(self) -> str:
        return (f"Matrix identity {self.client_id!r} target {ascii(self.target_id)} "
                f"failed ({self.reason}); preserve its state and resume with this client ID")
