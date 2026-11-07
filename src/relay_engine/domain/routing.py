from dataclasses import dataclass

from relay_engine.domain.models import ContentKind, JsonValue


@dataclass(frozen=True, slots=True)
class ExistsCondition:
    path: str


@dataclass(frozen=True, slots=True)
class EqualsCondition:
    path: str
    value: JsonValue


@dataclass(frozen=True, slots=True)
class InCondition:
    path: str
    values: tuple[JsonValue, ...]


type JsonPredicate = ExistsCondition | EqualsCondition | InCondition


@dataclass(frozen=True, slots=True)
class RoutePredicate:
    content_kind: ContentKind | None = None
    json_field: JsonPredicate | None = None


@dataclass(frozen=True, slots=True)
class RoutingTarget:
    id: str
    client_id: str
    destination: dict[str, JsonValue]
    accepted_content_kinds: frozenset[ContentKind]
