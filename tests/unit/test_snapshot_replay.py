import json
from pathlib import Path
from typing import Final
from unittest import TestCase

from pydantic import JsonValue, ValidationError

from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import JsonFieldCondition
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.routing_snapshot import (
    RoutingSnapshotPayload,
    routing_snapshot_payload,
)
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL

OPERANDS: Final[tuple[dict[str, JsonValue], ...]] = (
    {"path": "status", "operator": "exists"},
    {"path": "status", "operator": "in", "values": [None, "ready", {"codes": [1, False]}]},
    {"path": "status", "operator": "equals", "value": None},
    {"path": "status", "operator": "equals", "value": {"codes": [1, False, None]}},
)


class SnapshotReplayTests(TestCase):
    def test_replays_snapshot_when_complete_example_is_serialized(self) -> None:
        """Given the complete example; When replaying its JSON payload; Then retain all rules."""
        path = Path(__file__).resolve().parents[2] / "configs/relay.example.yaml"
        parsed = parse_configuration(
            path.read_text(encoding="utf-8"), builtin_registry(), ENVIRONMENT
        )
        payload = routing_snapshot_payload(parsed.config)

        replayed = RoutingSnapshotPayload.model_validate_json(parsed.snapshot.rules_json)

        self.assertEqual(replayed, payload)

    def test_replays_routes_when_json_field_operators_are_serialized(self) -> None:
        """Given each operator; When replaying snapshot JSON; Then preserve operand semantics."""
        for operand in OPERANDS:
            text = MINIMAL.replace(
                "when: {content_kind: json}", f"when: {{json_field: {json.dumps(operand)}}}"
            )
            parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)
            expected = JsonFieldCondition.model_validate(operand)

            with self.subTest(operand=operand):
                replayed = RoutingSnapshotPayload.model_validate_json(parsed.snapshot.rules_json)

                self.assertEqual(replayed.routes[0].when.json_field, expected)

    def test_dumps_active_operands_when_condition_is_serialized_as_json(self) -> None:
        """Given each operator; When dumping JSON; Then omit defaults but keep equals null."""
        for operand in OPERANDS:
            condition = JsonFieldCondition.model_validate(operand)

            with self.subTest(operand=operand):
                serialized = (
                    condition.model_dump(mode="json"),
                    json.loads(condition.model_dump_json()),
                )

                for document in serialized:
                    self.assertEqual(document, operand)

    def test_replays_condition_when_python_dump_is_validated(self) -> None:
        """Given each operator; When replaying its Python dump; Then retain active operands."""
        for operand in OPERANDS:
            condition = JsonFieldCondition.model_validate(operand)

            with self.subTest(operand=operand):
                document = condition.model_dump()
                replayed = JsonFieldCondition.model_validate(document)

                self.assertEqual(replayed, condition)
                self.assertEqual(set(document), set(operand))

    def test_canonicalizes_snapshot_when_irrelevant_values_is_null(self) -> None:
        """Given valid optional values null; When snapshotting; Then match the omitted form."""
        for operand in OPERANDS:
            if "values" in operand:
                continue
            explicit = {**operand, "values": None}
            baseline_text = MINIMAL.replace(
                "when: {content_kind: json}", f"when: {{json_field: {json.dumps(operand)}}}"
            )
            explicit_text = MINIMAL.replace(
                "when: {content_kind: json}", f"when: {{json_field: {json.dumps(explicit)}}}"
            )
            baseline = parse_configuration(baseline_text, builtin_registry(), ENVIRONMENT)
            expanded = parse_configuration(explicit_text, builtin_registry(), ENVIRONMENT)

            with self.subTest(operand=operand):
                baseline_json = routing_snapshot_payload(baseline.config).model_dump_json()
                expanded_json = routing_snapshot_payload(expanded.config).model_dump_json()

                self.assertEqual(expanded_json, baseline_json)
                self.assertEqual(expanded.snapshot, baseline.snapshot)

    def test_rejects_condition_when_operands_do_not_match_operator(self) -> None:
        """Given inappropriate operands; When validating JSON; Then keep the strict contract."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"operator": "exists", "value": None},
            {"operator": "exists", "values": []},
            {"operator": "equals"},
            {"operator": "equals", "value": None, "values": [None]},
            {"operator": "in"},
            {"operator": "in", "values": None},
            {"operator": "in", "values": []},
            {"operator": "in", "values": ["ready"], "value": None},
        )

        for operand in invalid:
            with self.subTest(operand=operand), self.assertRaises(ValidationError):
                JsonFieldCondition.model_validate_json(json.dumps({"path": "status", **operand}))
