import json
from dataclasses import dataclass
from string import Formatter
from typing import assert_never

from relay_engine.domain.models import InboundMessage, JsonContent, JsonValue, TextContent
from relay_engine.domain.processor_options import (
    CompactOptions,
    JsonFieldOptions,
    JsonToTextOptions,
    KeywordOptions,
    PrefixOptions,
    ReplaceOptions,
)
from relay_engine.domain.routing import EqualsCondition, ExistsCondition, InCondition, JsonPredicate
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing.rules import matches_json


def _text(message: InboundMessage) -> TextContent:
    match message.content:
        case TextContent() as content:
            return content
        case JsonContent():
            raise RoutingError("processor_input_kind")
        case unreachable:
            assert_never(unreachable)


def _json(message: InboundMessage) -> JsonContent:
    match message.content:
        case JsonContent() as content:
            return content
        case TextContent():
            raise RoutingError("processor_input_kind")
        case unreachable:
            assert_never(unreachable)


def _canonical(value: JsonValue) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


@dataclass(frozen=True, slots=True)
class KeywordFilter:
    options: KeywordOptions

    async def process(self, message: InboundMessage) -> TextContent | None:
        content = _text(message)
        if self.options.case_sensitive:
            matched = any(keyword in content.text for keyword in self.options.keywords)
        else:
            folded = content.text.casefold()
            matched = any(keyword.casefold() in folded for keyword in self.options.keywords)
        return content if matched != self.options.exclude else None


@dataclass(frozen=True, slots=True)
class JsonFieldFilter:
    options: JsonFieldOptions

    async def process(self, message: InboundMessage) -> JsonContent | None:
        content = _json(message)
        predicate: JsonPredicate
        match self.options.operator:
            case "exists":
                predicate = ExistsCondition(path=self.options.path)
            case "equals":
                predicate = EqualsCondition(path=self.options.path, value=self.options.value)
            case "in":
                assert self.options.values is not None
                predicate = InCondition(path=self.options.path, values=self.options.values)
            case unreachable:
                assert_never(unreachable)
        return content if matches_json(content.value, predicate) else None


@dataclass(frozen=True, slots=True)
class TextReplace:
    options: ReplaceOptions

    async def process(self, message: InboundMessage) -> TextContent:
        content = _text(message)
        text = content.text.replace(self.options.old, self.options.new)
        return content if text == content.text else TextContent(text=text)


@dataclass(frozen=True, slots=True)
class TextPrefix:
    options: PrefixOptions

    async def process(self, message: InboundMessage) -> TextContent:
        content = _text(message)
        return content if not self.options.prefix else TextContent(
            text=self.options.prefix + content.text
        )


@dataclass(frozen=True, slots=True)
class JsonCompact:
    options: CompactOptions

    async def process(self, message: InboundMessage) -> TextContent:
        return TextContent(text=_canonical(_json(message).value))


@dataclass(frozen=True, slots=True)
class JsonToText:
    options: JsonToTextOptions

    async def process(self, message: InboundMessage) -> TextContent:
        payload = _json(message).value
        parts: list[str] = []
        for literal, field, _, _ in Formatter().parse(self.options.template):
            parts.append(literal)
            if field is None:
                continue
            match payload:
                case dict() if field in payload:
                    value = payload[field]
                case dict() | list() | str() | int() | float() | bool() | None:
                    raise RoutingError("template_missing_field")
                case unreachable:
                    assert_never(unreachable)
            match value:
                case str():
                    parts.append(value)
                case dict() | list() | int() | float() | bool() | None:
                    parts.append(_canonical(value))
                case unreachable:
                    assert_never(unreachable)
        return TextContent(text="".join(parts))
