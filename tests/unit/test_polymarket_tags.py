from typing import Final
from unittest import TestCase

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_tags import (
    PolymarketTag,
    PolymarketTagCollection,
    PolymarketTagId,
    has_excluded_tag,
)

EXCLUDED_IDS: Final = frozenset({"1", "21", "100639"})
MALFORMED_TAGS: Final[tuple[JsonValue, ...]] = (
    "1", 1, True, 1.0, {}, {"id": "1"},
    [None], ["1"], [1], [True], [1.0], [[]], [{}],
    [{"id": None}], [{"id": 1}], [{"id": True}], [{"id": False}], [{"id": 1.5}],
    [{"id": []}], [{"id": {}}], [{"id": ["1"]}], [{"id": ""}], [{"id": "0"}],
    [{"id": "01"}], [{"id": "+1"}], [{"id": "-1"}], [{"id": " 1"}], [{"id": "1 "}],
    [{"id": "1\n"}], [{"id": "1.0"}], [{"id": "\u0661"}], [{"id": "\uff11"}],
    [{"id": "1\u0661"}], [{"id": "\u0967"}],
)


class PolymarketTagTests(TestCase):
    def test_reports_membership_when_collection_is_valid(self) -> None:
        """Given valid tags; When checking exclusions; Then only IDs match with OR semantics."""
        cases: tuple[tuple[JsonValue, bool], ...] = (
            (None, False),
            ([], False),
            ([{"id": "1"}], True),
            ([{"id": "21"}], True),
            ([{"id": "100639"}], True),
            ([{"id": "2"}], False),
            ([{"id": "2"}, {"id": "21"}], True),
            ([{"id": "1"}, {"id": "21"}, {"id": "100639"}], True),
            ([{"id": "21"}, {"id": "21"}], True),
            ([{"id": "2", "label": "1", "slug": "21"}], False),
            ([{"id": "2", "label": {"id": "1"}, "slug": ["21"]}], False),
            ([{"id": "1", "label": {"nested": True}, "slug": [False]}], True),
            ([{"id": "2", "label": None, "slug": False}], False),
            ([{"id": "1", "label": None, "slug": False}], True),
        )
        for tags, expected in cases:
            with self.subTest(tags=tags):
                matched = has_excluded_tag(tags, EXCLUDED_IDS)

                self.assertIs(matched, expected)

    def test_matches_when_policy_uses_other_canonical_ids(self) -> None:
        """Given an unrelated configured ID; When present; Then match without hardcoded IDs."""
        tags: JsonValue = [{"id": "700"}]

        matched = has_excluded_tag(tags, frozenset({"700"}))

        self.assertIs(matched, True)

    def test_rejects_when_enabled_collection_or_id_is_malformed(self) -> None:
        """Given invalid wire data; When exclusions are enabled; Then raise ValidationError."""
        for tags in MALFORMED_TAGS:
            with self.subTest(tags=tags):
                with self.assertRaises(ValidationError) as raised:
                    has_excluded_tag(tags, EXCLUDED_IDS)

                self.assertIs(type(raised.exception), ValidationError)

    def test_validates_all_tags_when_first_tag_matches(self) -> None:
        """Given a match before a bad ID; When checked; Then report the later validation failure."""
        tags: JsonValue = [{"id": "1"}, {"id": "01"}]

        with self.assertRaises(ValidationError) as raised:
            has_excluded_tag(tags, EXCLUDED_IDS)

        self.assertIs(type(raised.exception), ValidationError)
        self.assertEqual(raised.exception.errors()[0]["loc"], (1, "id"))

    def test_bypasses_validation_when_default_exclusions_are_empty(self) -> None:
        """Given malformed tags; When using the empty default policy; Then return false."""
        for tags in MALFORMED_TAGS:
            with self.subTest(tags=tags):
                matched = has_excluded_tag(tags)

                self.assertIs(matched, False)

    def test_bypasses_validation_when_explicit_exclusions_are_empty(self) -> None:
        """Given a match followed by invalid tags; When policy is empty; Then bypass validation."""
        tags: JsonValue = [{"id": "1"}, {"id": None}]

        matched = has_excluded_tag(tags, frozenset())

        self.assertIs(matched, False)

    def test_matches_late_tag_when_collection_exceeds_ten(self) -> None:
        """Given twelve valid tags; When only the last is excluded; Then impose no Top10 cap."""
        tags: JsonValue = [{"id": str(index)} for index in range(1, 13)]

        matched = has_excluded_tag(tags, frozenset({"12"}))

        self.assertIs(matched, True)

    def test_preserves_id_when_alias_receives_canonical_strings(self) -> None:
        """Given canonical IDs including an unbounded one; When parsed; Then preserve strings."""
        adapter: TypeAdapter[str] = TypeAdapter(PolymarketTagId)
        for identifier in ("1", "21", "100639", "9" * 5000):
            with self.subTest(length=len(identifier)):
                parsed = adapter.validate_python(identifier)

                self.assertEqual(parsed, identifier)

    def test_rejects_id_when_alias_receives_noncanonical_input(self) -> None:
        """Given numeric or noncanonical IDs; When parsing the alias alone; Then reject them."""
        adapter: TypeAdapter[str] = TypeAdapter(PolymarketTagId)
        invalid: tuple[JsonValue, ...] = (1, "01", "1\n")
        for identifier in invalid:
            with self.subTest(identifier=identifier), self.assertRaises(ValidationError):
                adapter.validate_python(identifier)

    def test_ignores_extra_fields_when_tag_has_valid_id(self) -> None:
        """Given unexpected label/slug types; When parsing a tag; Then retain only its ID."""
        document: JsonValue = {"id": "1", "label": {"private": []}, "slug": 12}

        tag = PolymarketTag.model_validate(document)

        self.assertEqual(tag.model_dump(), {"id": "1"})

    def test_rejects_assignment_when_tag_is_frozen(self) -> None:
        """Given a validated tag; When replacing its ID; Then reject model mutation."""
        tag = PolymarketTag.model_validate({"id": "1"})

        with self.assertRaises(ValidationError) as raised:
            tag.id = "21"

        self.assertEqual(raised.exception.errors()[0]["type"], "frozen_instance")

    def test_rejects_assignment_when_collection_is_frozen(self) -> None:
        """Given a validated collection; When replacing its root; Then reject model mutation."""
        collection = PolymarketTagCollection.model_validate([{"id": "1"}])

        with self.assertRaises(ValidationError) as raised:
            collection.root = None

        self.assertEqual(raised.exception.errors()[0]["type"], "frozen_instance")

    def test_rejects_tuple_when_collection_requires_strict_list(self) -> None:
        """Given a tuple of valid tags; When parsing the wire model; Then do not coerce to list."""
        tags = ({"id": "1"},)

        with self.assertRaises(ValidationError) as raised:
            PolymarketTagCollection.model_validate(tags)

        self.assertEqual(raised.exception.errors()[0]["type"], "list_type")
