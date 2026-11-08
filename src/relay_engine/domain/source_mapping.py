from dataclasses import dataclass

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import MAX_EVENT_BYTES, ContentKind


@dataclass(frozen=True, slots=True)
class JsonEventMapping:
    content_path: str
    content_kind: ContentKind
    external_id_path: str | None = None
    occurred_at_path: str | None = None
    max_event_bytes: int = MAX_EVENT_BYTES

    def __post_init__(self) -> None:
        if type(self.max_event_bytes) is not int or not 0 < self.max_event_bytes <= MAX_EVENT_BYTES:
            raise ValueConstraintError("max_event_bytes must be a positive supported integer limit")
