from unittest import TestCase

from relay_engine.domain.models import JsonContent, JsonValue, TextContent
from relay_engine.domain.routing import (
    EqualsCondition,
    ExistsCondition,
    InCondition,
    JsonPredicate,
    RoutePredicate,
)
from relay_engine.processing.rules import matches_json, matches_route


class JsonRuleTests(TestCase):
    def test_matches_exists_when_nested_value_is_null(self) -> None:
        """Given an explicit nested null; When checking existence; Then it exists."""
        value: JsonValue = {"event": {"status": None}}

        result = matches_json(value, ExistsCondition(path="event.status"))

        self.assertTrue(result)

    def test_rejects_all_operators_when_path_is_missing(self) -> None:
        """Given a missing path; When applying any operator; Then null is not a match."""
        predicates: tuple[JsonPredicate, ...] = (
            ExistsCondition(path="event.status"),
            EqualsCondition(path="event.status", value=None),
            InCondition(path="event.status", values=(None, False, 0)),
        )
        for predicate in predicates:
            with self.subTest(predicate=predicate):
                result = matches_json({"event": {}}, predicate)

                self.assertFalse(result)

    def test_rejects_traversal_when_intermediate_value_is_not_an_object(self) -> None:
        """Given scalar/array intermediates; When traversing keys; Then stop as missing."""
        values: tuple[JsonValue, ...] = (None, False, 1, 1.5, "text", [{"status": 1}])
        for value in values:
            with self.subTest(value=value):
                result = matches_json({"event": value}, ExistsCondition(path="event.status"))

                self.assertFalse(result)

    def test_rejects_array_index_when_path_looks_numeric(self) -> None:
        """Given an array payload; When traversing a numeric segment; Then never index it."""
        value: JsonValue = {"events": [{"status": "ready"}]}

        result = matches_json(value, ExistsCondition(path="events.0.status"))

        self.assertFalse(result)

    def test_rejects_condition_when_root_is_scalar_or_array(self) -> None:
        """Given nonobject JSON roots; When looking up a field; Then it is missing."""
        values: tuple[JsonValue, ...] = (None, False, 1, 1.5, "status", [{"status": None}])
        for value in values:
            with self.subTest(value=value):
                result = matches_json(value, ExistsCondition(path="status"))

                self.assertFalse(result)

    def test_compares_json_types_when_equals_evaluates_nested_values(self) -> None:
        """Given JSON value pairs; When comparing; Then retain JSON numeric/type semantics."""
        pairs: tuple[tuple[JsonValue, JsonValue, bool], ...] = (
            (None, None, True),
            (False, False, True),
            (True, 1, False),
            (0, False, False),
            (1.0, True, False),
            (1, 1.0, True),
            (1.5, 1, False),
            ("1", 1, False),
            ("one", "one", True),
            ("one", "One", False),
            ([1, None], [1.0, None], True),
            ([1, 2], [2, 1], False),
            ([1], [1, 2], False),
            ([False], [0], False),
            ({"a": 1, "b": [None]}, {"b": [None], "a": 1.0}, True),
            ({"a": False}, {"a": 0}, False),
            ({"a": 1}, {"b": 1}, False),
            ({"a": 1}, [1], False),
            ([1], {"a": 1}, False),
        )
        for actual, expected, matches in pairs:
            with self.subTest(actual=actual, expected=expected):
                result = matches_json(
                    {"event": {"value": actual}},
                    EqualsCondition(path="event.value", value=expected),
                )

                self.assertEqual(result, matches)

    def test_matches_membership_when_any_operand_is_json_equal(self) -> None:
        """Given ordered structural operands; When matching membership; Then use JSON equality."""
        condition = InCondition(path="value", values=(None, {"a": [1]}, "ready"))
        cases: tuple[tuple[JsonValue, bool], ...] = (
            (None, True), ({"a": [1.0]}, True), ({"a": [True]}, False), ("ready", True),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                result = matches_json({"value": value}, condition)

                self.assertEqual(result, expected)


class RouteRuleTests(TestCase):
    def test_matches_any_content_when_predicate_is_empty(self) -> None:
        """Given no restrictions; When matching text or JSON; Then accept both kinds."""
        for content in (TextContent(text="ready"), JsonContent(value=None)):
            with self.subTest(content=content):
                result = matches_route(content, RoutePredicate())

                self.assertTrue(result)

    def test_requires_both_conditions_when_kind_and_json_rule_are_present(self) -> None:
        """Given a kind and JSON predicate; When matching; Then require their conjunction."""
        predicate = RoutePredicate(
            content_kind="json", json_field=EqualsCondition(path="status", value="ready")
        )
        cases = (
            (JsonContent(value={"status": "ready"}), True),
            (JsonContent(value={"status": "other"}), False),
            (TextContent(text="ready"), False),
        )
        for content, expected in cases:
            with self.subTest(content=content):
                result = matches_route(content, predicate)

                self.assertEqual(result, expected)

    def test_rejects_text_when_only_json_field_is_specified(self) -> None:
        """Given a JSON rule without a kind guard; When receiving text; Then do not match."""
        predicate = RoutePredicate(json_field=ExistsCondition(path="status"))

        result = matches_route(TextContent(text="status"), predicate)

        self.assertFalse(result)

    def test_rejects_kind_when_only_other_kind_is_allowed(self) -> None:
        """Given a text-only rule; When receiving JSON; Then do not match."""
        result = matches_route(JsonContent(value={}), RoutePredicate(content_kind="text"))

        self.assertFalse(result)
