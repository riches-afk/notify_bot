from copy import deepcopy
from dataclasses import dataclass, field
from math import isfinite
from typing import Final

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import MAX_EVENT_BYTES, ContentKind, JsonValue
from relay_engine.domain.network import Socks5Proxy

_MAX_MESSAGE_BYTES: Final = 1_048_576


@dataclass(frozen=True, slots=True)
class WebSocketExecutionSettings:
    url: str
    content_path: str
    content_kind: ContentKind
    literal_headers: tuple[tuple[str, str], ...] = ()
    secret_headers: tuple[tuple[str, str], ...] = ()
    subprotocols: tuple[str, ...] = ()
    subscription_json: JsonValue = None
    external_id_path: str | None = None
    connect_timeout_seconds: float = 10
    heartbeat_seconds: float = 25
    close_timeout_seconds: float = 5
    max_event_bytes: int = MAX_EVENT_BYTES
    max_message_bytes: int = _MAX_MESSAGE_BYTES
    reconnect_max_seconds: int = 60
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        for name, timeout in (
            ("connect_timeout_seconds", self.connect_timeout_seconds),
            ("heartbeat_seconds", self.heartbeat_seconds),
            ("close_timeout_seconds", self.close_timeout_seconds),
        ):
            if not isfinite(timeout) or timeout <= 0:
                raise ValueConstraintError(f"{name} must be finite and positive")
        for name, value, maximum in (
            ("max_event_bytes", self.max_event_bytes, MAX_EVENT_BYTES),
            ("max_message_bytes", self.max_message_bytes, _MAX_MESSAGE_BYTES),
        ):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueConstraintError(f"{name} must be a positive supported integer limit")
        if type(self.reconnect_max_seconds) is not int or not 1 <= self.reconnect_max_seconds <= 60:
            raise ValueConstraintError("reconnect_max_seconds must be an integer from 1 to 60")
        object.__setattr__(self, "subscription_json", deepcopy(self.subscription_json))
