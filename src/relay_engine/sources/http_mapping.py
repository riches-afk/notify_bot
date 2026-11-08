import json
import math
from typing import assert_never

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.source_mapping import JsonEventMapping
from relay_engine.sources.json_mapping import decode_page as decode_page
from relay_engine.sources.json_mapping import field_value, map_event


def cursor_text(value: JsonValue) -> str:
    match value:
        case str():
            try:
                value.encode("utf-8")
            except UnicodeError:
                raise SourceError("checkpoint") from None
            return value
        case bool() | int():
            return json.dumps(value, allow_nan=False, separators=(",", ":"))
        case float() if math.isfinite(value):
            return json.dumps(value, allow_nan=False, separators=(",", ":"))
        case float() | None | list() | dict():
            raise SourceError("checkpoint")
        case unreachable:
            assert_never(unreachable)


def map_page(document: JsonValue, settings: HttpExecutionSettings) -> SourceBatch:
    items = document if settings.items_path is None else field_value(document, settings.items_path)
    match items:
        case list():
            if len(items) > settings.max_batch_events:
                raise SourceError("limit")
            mapping = JsonEventMapping(
                content_path=settings.content_path, content_kind=settings.content_kind,
                external_id_path=settings.external_id_path,
                occurred_at_path=settings.occurred_at_path,
                max_event_bytes=settings.max_event_bytes,
            )
            events = tuple(map_event(item, mapping) for item in items)
        case str() | int() | float() | bool() | None | dict():
            raise SourceError("mapping")
        case unreachable:
            assert_never(unreachable)
    checkpoint = None
    if settings.next_checkpoint_path is not None:
        checkpoint = field_value(document, settings.next_checkpoint_path, "checkpoint")
        if checkpoint is not None:
            cursor_text(checkpoint)
    return SourceBatch(events=events, has_checkpoint=checkpoint is not None, checkpoint=checkpoint)
