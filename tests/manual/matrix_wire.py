from typing import Literal

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, JsonValue


def matrix_error(status: int, code: str) -> web.Response:
    return web.json_response({"errcode": code, "error": "Synthetic fixture failure"}, status=status)


class WireModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class DeviceKeys(WireModel):
    algorithms: list[str]
    user_id: str
    device_id: str
    keys: dict[str, str]
    signatures: dict[str, dict[str, str]]


class OneTimeKey(WireModel):
    key: str
    signatures: dict[str, dict[str, str]]


class KeyUpload(WireModel):
    device_keys: DeviceKeys | None = None
    one_time_keys: dict[str, OneTimeKey] = Field(default_factory=dict, max_length=100)


class KeyQuery(WireModel):
    device_keys: dict[str, list[str]] = Field(max_length=16)
    timeout: int | None = None
    token: str | None = None


class KeyClaim(WireModel):
    one_time_keys: dict[str, dict[str, Literal["signed_curve25519"]]] = Field(max_length=16)
    timeout: int | None = None


class OlmCiphertext(WireModel):
    type: Literal[0, 1]
    body: str = Field(min_length=1, max_length=65536)


class OlmContent(WireModel):
    algorithm: Literal["m.olm.v1.curve25519-aes-sha2"]
    sender_key: str
    ciphertext: dict[str, OlmCiphertext] = Field(min_length=1, max_length=16)


class ToDeviceSend(WireModel):
    messages: dict[str, dict[str, OlmContent]] = Field(max_length=16)


class MegolmContent(WireModel):
    algorithm: Literal["m.megolm.v1.aes-sha2"]
    sender_key: str
    ciphertext: str = Field(min_length=1, max_length=65536)
    session_id: str
    device_id: str


class WireEvent(WireModel):
    type: str
    sender: str
    content: dict[str, JsonValue]
    event_id: str | None = None
    origin_server_ts: int | None = None
    state_key: str | None = None

    def json_value(self) -> dict[str, JsonValue]:
        return self.model_dump(exclude_none=True)
