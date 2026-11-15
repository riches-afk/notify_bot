from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue


@dataclass(frozen=True, slots=True)
class VerifiedMatrixDevice:
    """Fresh self-signed identity, not an attestation of account or policy trust."""

    user_id: str = field(repr=False)
    device_id: str = field(repr=False)
    ed25519: str = field(repr=False)
    curve25519: str = field(repr=False)


class _WireModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)


class RoomDeviceKeysQuery(_WireModel):
    device_keys: dict[str, dict[str, dict[str, JsonValue]]] = Field(repr=False)
    failures: dict[str, JsonValue] = Field(repr=False)


class DeviceKeysQuery(RoomDeviceKeysQuery):
    device_keys: dict[str, Annotated[dict[str, dict[str, JsonValue]], Field(min_length=1)]] = Field(
        repr=False,
    )
    failures: dict[str, JsonValue] = Field(repr=False)


class DeviceKeyFields(_WireModel):
    user_id: str = Field(min_length=1, repr=False)
    device_id: str = Field(min_length=1, repr=False)
    algorithms: list[str] = Field(repr=False)
