from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Final, Literal
from urllib.parse import parse_qsl, quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationContent as _SasContent,
)
from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationReady,
    MatrixVerificationRequest,
)
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


@dataclass(frozen=True, slots=True)
class MatrixSasScope:
    peer_user_id: str = field(repr=False)
    peer_device_id: str = field(repr=False)
    transaction_id: str = field(repr=False)
    request_id: str = field(repr=False)


class _SasStart(_SasContent):
    method: Literal["m.sas.v1"]
    from_device: str = Field(min_length=1, repr=False)
    key_agreement_protocols: list[Literal["curve25519-hkdf-sha256", "curve25519"]] = Field(
        min_length=1,
    )
    hashes: list[Literal["sha256"]] = Field(min_length=1)
    message_authentication_codes: list[Literal["hkdf-hmac-sha256.v2", "hkdf-hmac-sha256"]] = Field(
        min_length=1,
    )
    short_authentication_string: list[Literal["emoji", "decimal"]] = Field(min_length=1)


class _SasAccept(_SasContent):
    method: Literal["m.sas.v1"]
    key_agreement_protocol: Literal["curve25519-hkdf-sha256", "curve25519"]
    hash: Literal["sha256"]
    message_authentication_code: Literal["hkdf-hmac-sha256.v2", "hkdf-hmac-sha256"]
    short_authentication_string: list[Literal["emoji", "decimal"]] = Field(min_length=1)
    commitment: str = Field(min_length=1, repr=False)


class _SasKey(_SasContent):
    key: str = Field(min_length=1, repr=False)


class _SasMac(_SasContent):
    mac: dict[str, str] = Field(min_length=1, repr=False)
    keys: str = Field(min_length=1, repr=False)


class _SasCancel(_SasContent):
    code: str = Field(min_length=1)
    reason: str = Field(min_length=1, repr=False)


class _SasEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    messages: dict[str, dict[str, dict[str, JsonValue]]] = Field(min_length=1, repr=False)


_SAS_CONTENT: Final[dict[str, type[_SasContent]]] = {
    "m.key.verification.request": MatrixVerificationRequest,
    "m.key.verification.ready": MatrixVerificationReady,
    "m.key.verification.done": MatrixVerificationDone,
    "m.key.verification.start": _SasStart,
    "m.key.verification.accept": _SasAccept, "m.key.verification.key": _SasKey,
    "m.key.verification.mac": _SasMac, "m.key.verification.cancel": _SasCancel,
}


class MatrixOnboardingPolicy(MatrixTransportPolicy):
    _sas: MatrixSasScope | None = None

    def disarm(self) -> None:
        super().disarm()
        self._sas = None

    @contextmanager
    def sas(self, scope: MatrixSasScope) -> Iterator[None]:
        """Grant one task the exact peer, SAS transaction and HTTP transaction until scope exit."""
        with self.attempt():
            if (
                not scope.peer_user_id.startswith("@") or ":" not in scope.peer_user_id
                or not scope.peer_device_id.strip()
                or any("*" in value for value in (scope.peer_user_id, scope.peer_device_id))
                or not scope.transaction_id.strip() or scope.request_id in {"", ".", ".."}
                or any(ord(character) <= 32 or ord(character) == 127
                       for character in scope.request_id)
            ):
                self._deny()
            self._sas = scope
            yield

    def check(self, method: str, path: str, data: str | None) -> bool:
        try:
            parsed = urlsplit(path)
        except ValueError:
            self._deny()
        root = "/_matrix/client/v3"
        if method == "GET" or (method == "POST" and parsed.path in {
            f"{root}/keys/upload", f"{root}/keys/query",
        }):
            return super().check(method, path, data)
        self._require_owner()
        scope = self._sas
        if (
            scope is None or method != "PUT" or data is None
            or parsed.scheme or parsed.netloc or parsed.fragment
            or any(ord(character) <= 32 or ord(character) == 127 or character == "\\"
                   for character in path)
            or any(key != "access_token" for key, _ in parse_qsl(parsed.query,
                                                                keep_blank_values=True))
        ):
            self._deny()
        for event_type, schema in _SAS_CONTENT.items():
            expected = f"{root}/sendToDevice/{event_type}/{quote(scope.request_id, safe='')}"
            if parsed.path != expected:
                continue
            try:
                envelope = _SasEnvelope.model_validate_json(data)
                if set(envelope.messages) != {scope.peer_user_id}:
                    self._deny()
                devices = envelope.messages[scope.peer_user_id]
                if set(devices) != {scope.peer_device_id}:
                    self._deny()
                content = schema.model_validate(devices[scope.peer_device_id])
            except ValidationError:
                self._deny()
            if content.transaction_id != scope.transaction_id:
                self._deny()
            return False
        self._deny()
