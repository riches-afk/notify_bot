from dataclasses import dataclass, field
from math import isfinite
from typing import Final

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import MAX_BATCH_EVENTS, MAX_EVENT_BYTES, ContentKind
from relay_engine.domain.network import Socks5Proxy

_MAX_DECODED_RESPONSE_BYTES: Final = 33_554_432


@dataclass(frozen=True, slots=True)
class HttpExecutionSettings:
    url: str
    content_path: str
    content_kind: ContentKind
    literal_headers: tuple[tuple[str, str], ...] = ()
    secret_headers: tuple[tuple[str, str], ...] = ()
    query_params: tuple[tuple[str, str], ...] = ()
    items_path: str | None = None
    external_id_path: str | None = None
    occurred_at_path: str | None = None
    cursor_query_param: str | None = None
    next_checkpoint_path: str | None = None
    timeout_seconds: float = 15
    max_event_bytes: int = MAX_EVENT_BYTES
    max_batch_events: int = MAX_BATCH_EVENTS
    max_decoded_response_bytes: int = _MAX_DECODED_RESPONSE_BYTES
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("HTTP timeout must be finite and positive")
        for name, value, maximum in (
            ("max_event_bytes", self.max_event_bytes, MAX_EVENT_BYTES),
            ("max_batch_events", self.max_batch_events, MAX_BATCH_EVENTS),
            ("max_decoded_response_bytes", self.max_decoded_response_bytes,
             _MAX_DECODED_RESPONSE_BYTES),
        ):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueConstraintError(f"{name} must be a positive supported integer limit")
        if (self.cursor_query_param is None) != (self.next_checkpoint_path is None):
            raise ValueConstraintError("cursor_query_param and next_checkpoint_path must be paired")
