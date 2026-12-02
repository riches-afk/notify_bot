import re
from dataclasses import dataclass, field
from ipaddress import AddressValueError, IPv6Address
from typing import Final

from relay_engine.domain.errors import ValueConstraintError

_SERVER_NAME: Final = re.compile(
    r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])"
    r"(?::(?P<port>[0-9]{1,5}))?",
)
_HTTPS_ORIGIN: Final = re.compile(r"https://([^/?#\s\x00-\x1f\x7f]+)/?", re.IGNORECASE)
_ROOM_ID: Final = re.compile(r"![^:\s\x00-\x1f\x7f-\x9f\ud800-\udfff/\\%?#]+:(.+)")
_HASH_ROOM_ID: Final = re.compile(r"![A-Za-z0-9_-]{43}")
_USER_ID: Final = re.compile(r"@[A-Za-z0-9._=/+-]+:(.+)")


def _valid_server_name(value: str) -> bool:
    matched = _SERVER_NAME.fullmatch(value)
    if matched is None:
        return False
    host = matched.group("host")
    port = matched.group("port")
    if port is not None and not 0 < int(port) <= 65535:
        return False
    if host.startswith("["):
        try:
            IPv6Address(host[1:-1])
        except AddressValueError:
            return False
    return True


def require_room_id(value: str) -> str:
    if _HASH_ROOM_ID.fullmatch(value) is not None:
        return value
    matched = _ROOM_ID.fullmatch(value)
    if (
        matched is None or not _valid_server_name(matched.group(1))
        or len(value.encode("utf-8")) > 255
    ):
        raise ValueConstraintError("Matrix room must be a canonical room ID")
    return value


@dataclass(frozen=True, slots=True)
class MatrixConnection:
    homeserver: str = field(repr=False)
    user_id: str = field(repr=False)
    device_id: str = field(repr=False)
    access_token: str = field(repr=False)
    pickle_key: str = field(repr=False)

    def __post_init__(self) -> None:
        origin = _HTTPS_ORIGIN.fullmatch(self.homeserver)
        if origin is None or not _valid_server_name(origin.group(1)):
            raise ValueConstraintError("Matrix homeserver must be an HTTPS origin")
        matched = _USER_ID.fullmatch(self.user_id)
        if matched is None or not _valid_server_name(matched.group(1)):
            raise ValueConstraintError("Matrix user must be a canonical user ID")
        if not self.device_id.strip() or not self.access_token.strip():
            raise ValueConstraintError("Matrix device and access token must be nonempty")
        if (
            len(self.pickle_key) < 32 or self.pickle_key == "DEFAULT_KEY"
            or not self.pickle_key.strip()
        ):
            raise ValueConstraintError("Matrix pickle key must be private and at least 32 chars")


@dataclass(frozen=True, slots=True)
class MatrixMessage:
    room_id: str = field(repr=False)
    body: str = field(repr=False)
    transaction_id: str = field(repr=False)
    formatted_body: str | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        require_room_id(self.room_id)
        if not self.body or not self.transaction_id:
            raise ValueConstraintError("Matrix message body and transaction ID must be nonempty")


@dataclass(frozen=True, slots=True)
class MatrixReceipt:
    event_id: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.event_id.strip():
            raise ValueConstraintError("Matrix receipt event ID must be nonempty")
