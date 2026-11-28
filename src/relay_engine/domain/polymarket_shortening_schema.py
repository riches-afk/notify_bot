import json
from math import isfinite
from typing import Final, Never, assert_never

from pydantic import Field, ValidationError

from relay_engine.domain.models import FrozenModel, JsonValue
from relay_engine.domain.polymarket_shortening_errors import (
    SummaryShorteningDetail,
    SummaryShorteningError,
    SummaryShorteningField,
)

type JsonObject = dict[str, JsonValue]


class ShorteningChild(FrozenModel):
    ordinal: int = Field(ge=1)
    label: str = Field(min_length=1, repr=False)


class ShorteningParent(FrozenModel):
    ordinal: int = Field(ge=1, le=10)
    title: str = Field(min_length=1, repr=False)
    children: list[ShorteningChild] = Field(max_length=3)


class ShorteningReply(FrozenModel):
    version: int = Field(ge=1, le=1)
    parents: list[ShorteningParent] = Field(min_length=1, max_length=10)


_FIELDS: Final[dict[str, SummaryShorteningField]] = {
    name: name for name in (
        "version", "parents", "ordinal", "title", "children", "label",
    )
}
_MAX_JSON_DEPTH: Final = 32


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise SummaryShorteningError(SummaryShorteningDetail(
                stage="json", failure_code="duplicate_key", field="document",
            ))
        result[key] = value
    return result


def _reject_constant(_text: str) -> Never:
    raise SummaryShorteningError(SummaryShorteningDetail(
        stage="json", failure_code="invalid_json", field="document",
    ))


def _finite_float(text: str) -> float:
    value = float(text)
    if not isfinite(value):
        _reject_constant(text)
    return value


def _schema_detail(error: ValidationError) -> SummaryShorteningDetail:
    issue = error.errors(include_url=False, include_context=False, include_input=False)[0]
    location = issue["loc"]
    parent_slot = None
    child_slot = None
    if (len(location) >= 2 and location[0] == "parents"
            and isinstance(location[1], int) and 0 <= location[1] < 10):
        parent_slot = location[1] + 1
        if (len(location) >= 4 and location[2] == "children"
                and isinstance(location[3], int) and 0 <= location[3] < 3):
            child_slot = location[3] + 1
    field = _FIELDS.get(str(location[-1]), "document") if location else "document"
    if issue["type"] == "string_unicode" and field in {"title", "label"}:
        return SummaryShorteningDetail(
            stage="label", failure_code="invalid_label", field=field,
            parent_slot=parent_slot, child_slot=child_slot,
        )
    return SummaryShorteningDetail(
        stage="schema", failure_code="schema_invalid",
        field=field,
        parent_slot=parent_slot, child_slot=child_slot,
    )


def decode_shortening_reply(text: str) -> ShorteningReply:
    """Contain decoder/schema failures without retaining their unsafe exception payloads."""
    detail = None
    try:
        document: JsonValue = json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except json.JSONDecodeError as error:
        detail = SummaryShorteningDetail(
            stage="json", failure_code="invalid_json", field="document",
            json_line=error.lineno, json_column=error.colno,
        )
    except (RecursionError, ValueError, OverflowError):
        detail = SummaryShorteningDetail(
            stage="json", failure_code="invalid_json", field="document",
        )
    if detail is not None:
        raise SummaryShorteningError(detail)
    pending: list[tuple[JsonValue, int]] = [(document, 0)]
    while pending:
        value, depth = pending.pop()
        if depth > _MAX_JSON_DEPTH:
            _reject_constant("")
        match value:
            case dict():
                pending.extend((child, depth + 1) for child in value.values())
            case list():
                pending.extend((child, depth + 1) for child in value)
            case str() | int() | float() | bool() | None:
                continue
            case unreachable:
                assert_never(unreachable)
    try:
        return ShorteningReply.model_validate(document)
    except ValidationError as error:
        detail = _schema_detail(error)
    raise SummaryShorteningError(detail)
