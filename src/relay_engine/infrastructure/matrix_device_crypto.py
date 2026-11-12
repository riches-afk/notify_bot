import re
from typing import TYPE_CHECKING, Final, assert_never

from pydantic import JsonValue, TypeAdapter, ValidationError
from vodozemac import (
    Curve25519PublicKey,
    Ed25519PublicKey,
    Ed25519Signature,
    KeyException,
    SignatureException,
)

from relay_engine.domain.matrix_errors import MatrixSessionError

if TYPE_CHECKING:
    class Api:
        @staticmethod
        def to_canonical_json(content_dict: dict[str, JsonValue]) -> str: ...
else:
    from nio.api import Api

_OBJECT: Final = TypeAdapter(dict[str, JsonValue])
_STRING: Final = TypeAdapter(str)
_KEY_ENCODING: Final = re.compile(r"[A-Za-z0-9+/]{43}=?")
_MAX_CANONICAL_INTEGER: Final = 2**53 - 1


def _key(value: JsonValue) -> str:
    encoded = _STRING.validate_python(value, strict=True)
    if _KEY_ENCODING.fullmatch(encoded) is None:
        raise MatrixSessionError("permanent")
    return encoded


def _require_canonical(value: JsonValue) -> None:
    match value:
        case dict() as mapping:
            for entry in mapping.values():
                _require_canonical(entry)
        case list() as entries:
            for entry in entries:
                _require_canonical(entry)
        case bool() | str() | None:
            return
        case int() as number:
            if abs(number) > _MAX_CANONICAL_INTEGER:
                raise MatrixSessionError("permanent")
        case float():
            raise MatrixSessionError("permanent")
        case unreachable:
            assert_never(unreachable)


def verify_device_signature(
    raw: dict[str, JsonValue], user_id: str, device_id: str,
) -> tuple[str, str]:
    """Authenticate all original signed fields using nio canonical JSON and native Ed25519."""
    try:
        keys = _OBJECT.validate_python(raw.get("keys"), strict=True)
        ed25519 = _key(keys.get(f"ed25519:{device_id}"))
        curve25519 = _key(keys.get(f"curve25519:{device_id}"))
        signatures = _OBJECT.validate_python(raw.get("signatures"), strict=True)
        signer = _OBJECT.validate_python(signatures.get(user_id), strict=True)
        signature = _STRING.validate_python(signer.get(f"ed25519:{device_id}"), strict=True)
        signed = {key: value for key, value in raw.items() if key not in {"signatures", "unsigned"}}
        _require_canonical(signed)
        message = Api.to_canonical_json(signed).encode("utf-8")
        signing_key = Ed25519PublicKey.from_base64(ed25519)
        Curve25519PublicKey.from_base64(curve25519)
        signing_key.verify_signature(message, Ed25519Signature.from_base64(signature))
    except (ValidationError, KeyException, SignatureException, UnicodeEncodeError):
        raise MatrixSessionError("permanent") from None
    return ed25519, curve25519
