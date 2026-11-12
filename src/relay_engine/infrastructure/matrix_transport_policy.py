import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal, NoReturn
from urllib.parse import parse_qsl, quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from relay_engine.domain.matrix import require_room_id
from relay_engine.domain.matrix_errors import MatrixSessionError


@dataclass(frozen=True, slots=True)
class MatrixRoomPermit:
    """Engine attestation issued only after roster, sharing and durable-save success."""

    room_id: str = field(repr=False)
    transaction_id: str = field(repr=False)
    session_id: str = field(repr=False)
    sender_key: str = field(repr=False)
    device_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class MatrixSharePermit:
    recipients: frozenset[tuple[str, str]] = field(repr=False)
    sender_key: str = field(repr=False)


class _WireModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class _MegolmEnvelope(_WireModel):
    algorithm: Literal["m.megolm.v1.aes-sha2"]
    ciphertext: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    sender_key: str = Field(min_length=1)
    device_id: str = Field(min_length=1)


class _OlmCiphertext(_WireModel):
    type: Literal[0, 1]
    body: str = Field(min_length=1)


class _OlmEnvelope(_WireModel):
    algorithm: Literal["m.olm.v1.curve25519-aes-sha2"]
    sender_key: str = Field(min_length=1)
    ciphertext: dict[str, _OlmCiphertext] = Field(min_length=1)


class _ToDevice(_WireModel):
    messages: dict[str, dict[str, _OlmEnvelope]] = Field(min_length=1)


class MatrixTransportPolicy:
    def __init__(
        self, room_id: str, *, save_account: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.room_id = require_room_id(room_id)
        self.save_account = save_account
        self._owner: asyncio.Task[None] | None = None
        self._room: MatrixRoomPermit | None = None
        self._sharing: MatrixSharePermit | None = None

    @contextmanager
    def attempt(self) -> Iterator[None]:
        """Own gates in one task; always revoke them on failure, cancellation or exit."""
        if self._owner is not None:
            self._deny()
        owner = asyncio.current_task()
        if owner is None:
            self._deny()
        self._owner = owner
        self.disarm()
        try:
            yield
        finally:
            self.disarm()
            self._owner = None

    def disarm(self) -> None:
        self._room = None
        self._sharing = None

    def _deny(self) -> NoReturn:
        self.disarm()
        raise MatrixSessionError("permanent") from None

    def _require_owner(self) -> None:
        if self._owner is None or self._owner is not asyncio.current_task():
            self._deny()

    def arm_room(self, permit: MatrixRoomPermit) -> None:
        self._require_owner()
        if permit.room_id != self.room_id or permit.transaction_id in {"", ".", ".."}:
            self._deny()
        self._room = permit

    def arm_sharing(self, permit: MatrixSharePermit) -> None:
        self._require_owner()
        if not permit.sender_key or any(
            not user or not device or "*" in (user, device) for user, device in permit.recipients
        ):
            self._deny()
        self._sharing = permit

    def check(self, method: str, path: str, data: str | None) -> bool:
        """Return whether durable account saving is required before this admitted request."""
        try:
            parsed = urlsplit(path)
        except ValueError:
            self._deny()
        if parsed.scheme or parsed.netloc or parsed.fragment or any(
            ord(character) <= 32 or ord(character) == 127 or character == "\\" for character in path
        ):
            self._deny()
        route = parsed.path
        root = "/_matrix/client/v3"
        room = f"{root}/rooms/{quote(self.room_id, safe='')}"
        allowed_query = {"access_token"}
        if method == "GET" and route == f"{root}/sync":
            allowed_query.update({"since", "full_state", "timeout", "set_presence", "filter"})
        if any(
            key not in allowed_query for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
        ):
            self._deny()
        if method == "GET" and route in {
            f"{root}/account/whoami", f"{root}/sync", f"{room}/joined_members",
            f"{room}/state/m.room.encryption", f"{room}/state/m.room.encryption/",
        } and data is None:
            return False
        if method == "POST" and route in {
            f"{root}/keys/upload", f"{root}/keys/query", f"{root}/keys/claim",
        }:
            upload = route == f"{root}/keys/upload"
            if upload and self.save_account is None:
                self._deny()
            return upload
        self._require_owner()
        if method != "PUT" or data is None:
            self._deny()
        try:
            if route.startswith(f"{root}/sendToDevice/m.room.encrypted/"):
                transaction = route.removeprefix(f"{root}/sendToDevice/m.room.encrypted/")
                if not transaction or "/" in transaction or transaction in {".", ".."}:
                    self._deny()
                self._check_sharing(_ToDevice.model_validate_json(data))
                return False
            permit = self._room
            if permit is None or route != (
                f"{room}/send/m.room.encrypted/{quote(permit.transaction_id, safe='')}"
            ):
                self._deny()
            envelope = _MegolmEnvelope.model_validate_json(data)
            if (envelope.session_id, envelope.sender_key, envelope.device_id) != (
                permit.session_id, permit.sender_key, permit.device_id,
            ):
                self._deny()
            self._room = None
            return False
        except ValidationError:
            self._deny()

    def _check_sharing(self, content: _ToDevice) -> None:
        permit = self._sharing
        if permit is None:
            self._deny()
        for user, devices in content.messages.items():
            if not devices or user == "*":
                self._deny()
            for device, envelope in devices.items():
                if device == "*" or (user, device) not in permit.recipients:
                    self._deny()
                if envelope.sender_key != permit.sender_key:
                    self._deny()
