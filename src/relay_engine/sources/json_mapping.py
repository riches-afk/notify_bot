import json
import math
from datetime import datetime
from typing import assert_never

from pydantic import ValidationError

from relay_engine.domain.models import (
    MAX_JSON_DEPTH,
    Content,
    JsonContent,
    JsonValue,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.polling import SourceError, SourceErrorCode
from relay_engine.domain.source_mapping import JsonEventMapping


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


def field_value(value: JsonValue, path: str, code: SourceErrorCode = "mapping") -> JsonValue:
    for key in path.split("."):
        match value:
            case dict() if key in value:
                value = value[key]
            case str() | int() | float() | bool() | None | list() | dict():
                raise SourceError(code)
            case unreachable:
                assert_never(unreachable)
    return value


def map_event(item: JsonValue, mapping: JsonEventMapping) -> SourceEvent:
    value = field_value(item, mapping.content_path)
    content: Content
    match mapping.content_kind:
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
    if mapping.external_id_path is not None:
        identifier = field_value(item, mapping.external_id_path)
        match identifier:
            case str() if identifier.strip():
                external_id = identifier
            case str() | int() | float() | bool() | None | list() | dict():
                raise SourceError("mapping")
            case unreachable:
                assert_never(unreachable)
    occurred_at = None
    if mapping.occurred_at_path is not None:
        timestamp = field_value(item, mapping.occurred_at_path)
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
    if len(event.model_dump_json().encode("utf-8")) > mapping.max_event_bytes:
        raise SourceError("limit")
    return event
