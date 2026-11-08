import json
import math
from datetime import datetime
from typing import assert_never

from pydantic import ValidationError

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import (
    MAX_JSON_DEPTH,
    Content,
    JsonContent,
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.polling import SourceError, SourceErrorCode


def _reject_constant(value: str) -> None:
    raise SourceError("decode")


def _strict_json(value: JsonValue, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise SourceError("decode")
    match value:
        case dict():
            for key, child in value.items():
                key.encode("utf-8")
                _strict_json(child, depth + 1)
        case list():
            for child in value:
                _strict_json(child, depth + 1)
        case str():
            value.encode("utf-8")
        case float() if not math.isfinite(value):
            raise SourceError("decode")
        case int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)


def decode_page(body: bytes) -> JsonValue:
    try:
        document: JsonValue = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
        _strict_json(document)
    except (ValueError, UnicodeError, RecursionError):
        raise SourceError("decode") from None
    return document


def _field(value: JsonValue, path: str, code: SourceErrorCode = "mapping") -> JsonValue:
    for key in path.split("."):
        match value:
            case dict() if key in value:
                value = value[key]
            case str() | int() | float() | bool() | None | list() | dict():
                raise SourceError(code)
            case unreachable:
                assert_never(unreachable)
    return value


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


def _event(item: JsonValue, settings: HttpExecutionSettings) -> SourceEvent:
    value = _field(item, settings.content_path)
    content: Content
    match settings.content_kind:
        case "json":
            content = JsonContent(value=value)
        case "text":
            match value:
                case str():
                    content = TextContent(text=value)
                case int() | float() | bool() | None | list() | dict():
                    raise SourceError("mapping")
                case unreachable:
                    assert_never(unreachable)
        case unreachable:
            assert_never(unreachable)
    external_id = None
    if settings.external_id_path is not None:
        identifier = _field(item, settings.external_id_path)
        match identifier:
            case str() if identifier.strip():
                external_id = identifier
            case str() | int() | float() | bool() | None | list() | dict():
                raise SourceError("mapping")
            case unreachable:
                assert_never(unreachable)
    occurred_at = None
    if settings.occurred_at_path is not None:
        timestamp = _field(item, settings.occurred_at_path)
        match timestamp:
            case str():
                try:
                    occurred_at = datetime.fromisoformat(timestamp)
                except ValueError:
                    raise SourceError("mapping") from None
                if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
                    raise SourceError("mapping")
            case int() | float() | bool() | None | list() | dict():
                raise SourceError("mapping")
            case unreachable:
                assert_never(unreachable)
    try:
        event = SourceEvent(external_id=external_id, occurred_at=occurred_at, content=content)
    except ValidationError:
        raise SourceError("limit") from None
    if len(event.model_dump_json().encode("utf-8")) > settings.max_event_bytes:
        raise SourceError("limit")
    return event


def map_page(document: JsonValue, settings: HttpExecutionSettings) -> SourceBatch:
    items = document if settings.items_path is None else _field(document, settings.items_path)
    match items:
        case list():
            if len(items) > settings.max_batch_events:
                raise SourceError("limit")
            events = tuple(_event(item, settings) for item in items)
        case str() | int() | float() | bool() | None | dict():
            raise SourceError("mapping")
        case unreachable:
            assert_never(unreachable)
    checkpoint = None
    if settings.next_checkpoint_path is not None:
        checkpoint = _field(document, settings.next_checkpoint_path, "checkpoint")
        if checkpoint is not None:
            cursor_text(checkpoint)
    return SourceBatch(events=events, has_checkpoint=checkpoint is not None, checkpoint=checkpoint)
