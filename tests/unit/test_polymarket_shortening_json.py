import json

import pytest

from relay_engine.domain.polymarket_shortening import parse_shortening_reply
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError
from tests.unit.polymarket_shortening_fixture import observation, reply


@pytest.mark.parametrize("text,code", [
    ("", "invalid_json"), (" ", "invalid_json"), ("```json\n{}\n```", "invalid_json"),
    ("{} {}", "invalid_json"), ('{"version":1,}', "invalid_json"),
    ('{"private-canary":NaN}', "invalid_json"),
    ('{"private-canary":Infinity}', "invalid_json"),
    ('{"private-canary":-Infinity}', "invalid_json"),
    ('{"private-canary":1e999999}', "invalid_json"),
    ('{"private-canary":' + "9" * 5000 + "}", "invalid_json"),
    ("[" * 2000 + "]" * 2000, "invalid_json"),
    ("[" * 2000, "invalid_json"),
    ('{"version":1,"version":1,"parents":[]}', "duplicate_key"),
    ('{"version":1,"parents":[{"ordinal":1,"title":"a","title":"b","children":[]}]}',
     "duplicate_key"),
    ('{"version":1,"parents":[{"ordinal":1,"title":"a","children":['
     '{"ordinal":7,"label":"a","label":"b"}]}]}', "duplicate_key"),
    ('{"unknown":{"private-canary":1,"private-canary":2}}', "duplicate_key"),
    ('{"version":1,"\\u0076ersion":1,"parents":[]}', "duplicate_key"),
])
def test_contains_decoder_failures_when_json_is_unsafe(text: str, code: str) -> None:
    # Given malformed, ambiguous, nonfinite or resource-pathological documents.
    prepared = observation()
    # When decoding without repair or substring extraction.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then errors contain only the fixed category, never decoder messages or user keys.
    error = raised.value
    assert error.detail.stage == "json"
    assert error.detail.failure_code == code
    assert error.detail.field == "document"
    assert "private-canary" not in str(error)
    assert "private-canary" not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize("text", [
    "null", "[]", "true", "1", '"text"', "{}",
    '{"version":true,"parents":[]}', '{"version":1.0,"parents":[]}',
    '{"version":"1","parents":[]}', '{"version":2,"parents":[]}',
    '{"version":1,"parents":null}', '{"version":1,"parents":[]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a","children":null}]}',
    '{"version":1,"parents":[{"ordinal":true,"title":"a","children":[]}]}',
    '{"version":1,"parents":[{"ordinal":1.0,"title":"a","children":[]}]}',
    '{"version":1,"parents":[{"ordinal":0,"title":"a","children":[]}]}',
    '{"version":1,"parents":[{"ordinal":11,"title":"a","children":[]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":null,"children":[]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"","children":[]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a"}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a","children":['
    '{"ordinal":7,"label":42}]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a","children":['
    '{"ordinal":false,"label":"a"}]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a","children":['
    '{"ordinal":2.0,"label":"a"}]}]}',
    '{"version":1,"parents":[{"ordinal":1,"title":"a","children":['
    '{"ordinal":0,"label":"a"}]}]}',
])
def test_rejects_schema_when_types_or_required_fields_are_invalid(text: str) -> None:
    # Given strict v1 schema violations that permissive coercion could otherwise accept.
    prepared = observation()
    # When validating the decoded document.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then schema failure is distinguished from correspondence and label checks.
    assert raised.value.detail.stage == "schema"
    assert raised.value.detail.failure_code == "schema_invalid"


@pytest.mark.parametrize("location", ["root", "parent", "child"])
def test_sanitizes_location_when_unknown_schema_keys_are_private(location: str) -> None:
    # Given an extra field at each object level, with no raw input allowed in reporting.
    prepared = observation()
    text = reply(prepared)
    needle = {"root": '"version":1', "parent": '"ordinal":1', "child": '"ordinal":7'}[location]
    text = text.replace(needle, needle + ',"private-canary":{"secret":"payload"}', 1)
    # When the first schema issue is reported.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then the dynamic extra key never becomes a public field or exception payload.
    assert raised.value.detail.failure_code == "schema_invalid"
    assert raised.value.detail.field == "document"
    assert "private-canary" not in repr(raised.value)
    assert "payload" not in repr(raised.value)
    assert raised.value.__context__ is None


@pytest.mark.parametrize("parents,children", [
    ([1], [7, 2]), ([1, 2, 3], [7, 2]), ([2, 1], [7, 2]), ([1, 1], [7, 2]),
    ([1, 2], [7]), ([1, 2], [7, 2, 11]), ([1, 2], [2, 7]), ([1, 2], [7, 7]),
    ([1, 2], [1, 2]), ([1, 2], [7, 10**100]),
])
def test_rejects_correspondence_when_ordered_ordinals_differ(
    parents: list[int], children: list[int],
) -> None:
    # Given missing, extra, duplicate, reordered or invented ordinals.
    prepared = observation()
    text = json.dumps({"version": 1, "parents": [
        {"ordinal": ordinal, "title": "P", "children": [
            {"ordinal": child, "label": "C"} for child in children
        ] if index == 0 else []} for index, ordinal in enumerate(parents)
    ]})
    # When matching against the exact frozen request sequence, before label validation.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then the entire patch fails, including noncontiguous child IDs becoming display positions.
    assert raised.value.detail.stage == "correspondence"
    assert raised.value.detail.failure_code == "item_mismatch"
    assert raised.value.detail.field in ("parents", "children")


def test_rejects_reparenting_when_all_global_ordinals_are_still_present() -> None:
    # Given a child moved from its original parent into the title-only parent.
    prepared = observation()
    text = ('{"version":1,"parents":[{"ordinal":1,"title":"P","children":['
            '{"ordinal":7,"label":"C"}]},{"ordinal":2,"title":"P","children":['
            '{"ordinal":2,"label":"D"}]}]}')
    # When matching child sequences under each original parent.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then global ID membership cannot substitute for parent correspondence.
    assert raised.value.detail.failure_code == "item_mismatch"
    assert raised.value.detail.parent_slot == 1


def test_reports_coordinates_when_json_syntax_fails() -> None:
    # Given syntax invalid on a known line and column, without sensitive text in the error.
    prepared = observation()
    # When decoding the complete document.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, '{\n"version": 1,\n"parents": @private-canary\n}')
    # Then only safe coordinates survive.
    assert (raised.value.detail.json_line, raised.value.detail.json_column) == (3, 12)
    assert str(raised.value) == "Polymarket summary shortening failed"


def test_reports_display_slots_when_schema_child_ordinal_is_seven() -> None:
    # Given a type error at display child 2 whose original ordinal is 2, after ordinal 7.
    prepared = observation()
    text = reply(prepared).replace('"ordinal":2,"label":', '"ordinal":true,"label":', 1)
    # When reporting the schema location.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then location fields describe bounded display positions, not upstream IDs.
    assert (raised.value.detail.parent_slot, raised.value.detail.child_slot) == (1, 2)
    assert raised.value.detail.field == "ordinal"


def test_allows_traceback_mutation_when_typed_error_crosses_context_manager() -> None:
    # Given the feature-owned error raised through pytest's context manager.
    prepared = observation()
    # When normal exception machinery attaches traceback state.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, "private-canary")
    raised.value.__traceback__ = None
    # Then the mutable error remains safe to format and inspect.
    assert raised.value.__traceback__ is None
    assert "private-canary" not in repr(raised.value)
