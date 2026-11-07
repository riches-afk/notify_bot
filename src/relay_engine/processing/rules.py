from typing import assert_never

from relay_engine.domain.models import Content, JsonContent, JsonValue, TextContent
from relay_engine.domain.routing import (
    EqualsCondition,
    ExistsCondition,
    InCondition,
    JsonPredicate,
    RoutePredicate,
)


def _lookup(value: JsonValue, path: str) -> tuple[bool, JsonValue]:
    current = value
    for key in path.split("."):
        match current:
            case dict():
                if key not in current:
                    return False, None
                current = current[key]
            case str() | int() | float() | bool() | list() | None:
                return False, None
            case unreachable:
                assert_never(unreachable)
    return True, current


def _json_equal(left: JsonValue, right: JsonValue) -> bool:
    match left:
        case bool():
            return type(right) is bool and left == right
        case int() | float():
            return type(right) in (int, float) and left == right
        case str() | None:
            return type(left) is type(right) and left == right
        case list():
            match right:
                case list():
                    return len(left) == len(right) and all(
                        _json_equal(item, other) for item, other in zip(left, right, strict=True)
                    )
                case str() | int() | float() | bool() | dict() | None:
                    return False
                case unreachable:
                    assert_never(unreachable)
        case dict():
            match right:
                case dict():
                    return left.keys() == right.keys() and all(
                        _json_equal(item, right[key]) for key, item in left.items()
                    )
                case str() | int() | float() | bool() | list() | None:
                    return False
                case unreachable:
                    assert_never(unreachable)
        case unreachable:
            assert_never(unreachable)


def matches_json(value: JsonValue, predicate: JsonPredicate) -> bool:
    found, actual = _lookup(value, predicate.path)
    if not found:
        return False
    match predicate:
        case ExistsCondition():
            return True
        case EqualsCondition(value=expected):
            return _json_equal(actual, expected)
        case InCondition(values=values):
            return any(_json_equal(actual, expected) for expected in values)
        case unreachable:
            assert_never(unreachable)


def matches_route(content: Content, predicate: RoutePredicate) -> bool:
    if predicate.content_kind is not None and content.kind != predicate.content_kind:
        return False
    if predicate.json_field is None:
        return True
    match content:
        case JsonContent(value=value):
            return matches_json(value, predicate.json_field)
        case TextContent():
            return False
        case unreachable:
            assert_never(unreachable)
