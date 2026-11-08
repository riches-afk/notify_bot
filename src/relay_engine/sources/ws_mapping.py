from typing import assert_never

from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.source_mapping import JsonEventMapping
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.json_mapping import decode_page, map_event


def map_message(message: str | bytes, settings: WebSocketExecutionSettings) -> SourceBatch:
    try:
        match message:
            case str():
                body = message.encode("utf-8")
            case bytes():
                body = message
            case unreachable:
                assert_never(unreachable)
    except UnicodeError:
        raise SourceError("decode") from None
    if len(body) > settings.max_message_bytes:
        raise SourceError("limit")
    document = decode_page(body)
    mapping = JsonEventMapping(
        content_path=settings.content_path, content_kind=settings.content_kind,
        external_id_path=settings.external_id_path, max_event_bytes=settings.max_event_bytes,
    )
    return SourceBatch(
        events=(map_event(document, mapping),), has_checkpoint=False, checkpoint=None,
    )
