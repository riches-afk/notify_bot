from typing import NamedTuple, assert_never

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import DeliveryIntent
from relay_engine.domain.routing_errors import RoutingErrorCode
from relay_engine.infrastructure.inbox_preparation import _json


class _IntentRow(NamedTuple):
    route_id: str
    target_id: str
    client_id: str
    destination_json: str
    content_json: str


def _prepare_intents(intents: tuple[DeliveryIntent, ...]) -> tuple[_IntentRow, ...]:
    rows: list[_IntentRow] = []
    pairs: set[tuple[str, str]] = set()
    for candidate in intents:
        try:
            intent = DeliveryIntent.model_validate(candidate.model_dump())
        except (ValidationError, ValueError):
            raise ValueConstraintError("invalid routing delivery intent") from None
        pair = (intent.route_id, intent.target_id)
        if pair in pairs:
            raise ValueConstraintError("routing intents contain duplicate route and target pairs")
        pairs.add(pair)
        rows.append(_IntentRow(
            intent.route_id, intent.target_id, intent.client_id,
            _json(intent.destination), intent.content.model_dump_json(),
        ))
    return tuple(rows)


def _failure_summary(code: RoutingErrorCode) -> str:
    match code:
        case "processor_input_kind":
            return "processor does not support the input content kind"
        case "template_missing_field":
            return "routing template requires a missing field"
        case "processor_failed":
            return "routing processor evaluation failed"
        case "plugin_missing":
            return "routing snapshot references an unavailable plugin"
        case "plugin_incompatible":
            return "routing snapshot references an incompatible plugin"
        case "snapshot_missing":
            return "routing snapshot is unavailable"
        case "snapshot_incompatible":
            return "routing snapshot is invalid or incompatible"
        case unreachable:
            assert_never(unreachable)
