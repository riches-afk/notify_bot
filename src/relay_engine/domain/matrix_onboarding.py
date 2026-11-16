from dataclasses import dataclass
from pathlib import PurePath
from typing import Literal, Self, assert_never

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix import (
    _HTTPS_ORIGIN,
    _USER_ID,
    MatrixConnection,
    _valid_server_name,
    require_room_id,
)
from relay_engine.domain.models import JsonValue


@dataclass(slots=True)
class MatrixOnboardingError(Exception):
    reason: Literal["state", "transition", "binding", "filesystem", "locked", "not_ready"]

    def __str__(self) -> str:
        return f"Matrix onboarding failed: {self.reason}"


class _OnboardingBase(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True,
    )

    schema_version: Literal[1, 2]
    client_id: str = Field(repr=False, min_length=1)
    target_id: str = Field(repr=False, min_length=1)
    homeserver: str = Field(repr=False)
    user_id: str = Field(repr=False)
    pickle_key: str = Field(repr=False, min_length=32)
    room_id: str | None = Field(repr=False)
    crypto_store_path: str = Field(repr=False)

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_version(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value not in (1, 2):
            raise ValueConstraintError("Unsupported Matrix onboarding schema")
        return value

    @field_validator("client_id", "target_id", "pickle_key")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueConstraintError("Matrix onboarding field must be nonempty")
        return value

    @field_validator("homeserver")
    @classmethod
    def require_homeserver(cls, value: str) -> str:
        origin = _HTTPS_ORIGIN.fullmatch(value)
        if origin is None or not _valid_server_name(origin.group(1)):
            raise ValueConstraintError("Matrix homeserver must be an HTTPS origin")
        return value

    @field_validator("user_id")
    @classmethod
    def require_user(cls, value: str) -> str:
        matched = _USER_ID.fullmatch(value)
        if matched is None or not _valid_server_name(matched.group(1)):
            raise ValueConstraintError("Matrix user must be a canonical user ID")
        return value

    @field_validator("room_id")
    @classmethod
    def require_room(cls, value: str | None) -> str | None:
        return None if value is None else require_room_id(value)

    @field_validator("crypto_store_path")
    @classmethod
    def require_absolute_path(cls, value: str) -> str:
        path = PurePath(value)
        if (not path.is_absolute() or ".." in path.parts or "\x00" in value
                or value.startswith("//") or str(path) != value):
            raise ValueConstraintError("Matrix crypto path must be an absolute local directory")
        return value


class MatrixLoginPending(_OnboardingBase):
    phase: Literal["login_pending"] = "login_pending"
    device_id: None = Field(repr=False)
    access_token: None = Field(repr=False)


class _AuthenticatedBase(_OnboardingBase):
    device_id: str = Field(repr=False)
    access_token: str = Field(repr=False)

    def connection(self) -> MatrixConnection:
        return MatrixConnection(
            self.homeserver, self.user_id, self.device_id, self.access_token, self.pickle_key,
        )

    @model_validator(mode="after")
    def require_connection(self) -> Self:
        self.connection()
        return self


class MatrixAuthenticated(_AuthenticatedBase):
    phase: Literal["authenticated"] = "authenticated"


class MatrixProvisioning(_AuthenticatedBase):
    phase: Literal["provisioning"] = "provisioning"


class MatrixVerifying(_AuthenticatedBase):
    phase: Literal["verifying"] = "verifying"
    room_id: str = Field(repr=False)


class MatrixReady(_AuthenticatedBase):
    phase: Literal["ready"] = "ready"
    room_id: str = Field(repr=False)


type MatrixOnboardingState = (
    MatrixLoginPending | MatrixAuthenticated | MatrixProvisioning | MatrixVerifying | MatrixReady
)


type MatrixOnboardingTrustMode = Literal["sas", "tofu"]


def select_onboarding_version(
    previous: Literal[1, 2] | None, trust_mode: MatrixOnboardingTrustMode | None,
    *, migrate_tofu: bool = False,
) -> Literal[1, 2]:
    match trust_mode:
        case "sas":
            if migrate_tofu:
                raise MatrixOnboardingError("transition")
            selected: Literal[1, 2] = 1
        case "tofu":
            selected = 2
        case None:
            selected = previous if previous is not None else 1
        case unreachable:
            assert_never(unreachable)
    if migrate_tofu:
        if previous is None:
            raise MatrixOnboardingError("transition")
        selected = 2
    if previous is not None and selected != previous and not migrate_tofu:
        raise MatrixOnboardingError("transition")
    return selected


def require_onboarding_transition(
    previous: MatrixOnboardingState | None, following: MatrixOnboardingState,
) -> None:
    match previous:
        case None:
            allowed = "login_pending"
        case MatrixLoginPending():
            allowed = "authenticated"
        case MatrixAuthenticated():
            allowed = "provisioning"
        case MatrixProvisioning():
            allowed = ("provisioning" if previous.schema_version == 2
                       and previous.room_id is None and following.room_id is not None
                       and following.phase == "provisioning" else "verifying")
        case MatrixVerifying():
            allowed = "ready"
        case MatrixReady():
            allowed = "verifying"
        case unreachable:
            assert_never(unreachable)
    if following.phase != allowed:
        raise MatrixOnboardingError("transition")
    if previous is None:
        return
    if previous.schema_version != following.schema_version:
        raise MatrixOnboardingError("transition")
    for retained, proposed in (
        (previous.client_id, following.client_id), (previous.target_id, following.target_id),
        (previous.homeserver, following.homeserver), (previous.user_id, following.user_id),
        (previous.pickle_key, following.pickle_key),
        (previous.crypto_store_path, following.crypto_store_path),
        (previous.device_id, following.device_id), (previous.access_token, following.access_token),
        (previous.room_id, following.room_id),
    ):
        if retained is not None and retained != proposed:
            raise MatrixOnboardingError("binding")
