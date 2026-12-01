import json
from dataclasses import replace

import pytest

from relay_engine.domain.polymarket_shortening import parse_shortening_reply
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError
from tests.unit.polymarket_shortening_fixture import parent as observation
from tests.unit.polymarket_shortening_fixture import reply


@pytest.mark.parametrize("text,code", [
    ("", "invalid_json"), (" ", "invalid_json"), ("```json\n{}\n```", "invalid_json"),
    ("{} {}", "invalid_json"), ('{"title":"a",}', "invalid_json"),
    ('{"private-canary":NaN}', "invalid_json"),
    ('{"private-canary":Infinity}', "invalid_json"),
    ('{"private-canary":-Infinity}', "invalid_json"),
    ('{"private-canary":1e999999}', "invalid_json"),
    ('{"private-canary":' + "9" * 5000 + "}", "invalid_json"),
    ("[" * 2000 + "]" * 2000, "invalid_json"),
    ("[" * 2000, "invalid_json"),
    ('{"title":"a","title":"b","markets":[]}', "duplicate_key"),
    ('{"title":"a","markets":[],"markets":[]}', "duplicate_key"),
    ('{"title":"a","markets":[{"id":7,"label":"a","label":"b"}]}', "duplicate_key"),
    ('{"title":"a","markets":[{"id":7,"id":7,"label":"a"}]}', "duplicate_key"),
    ('{"unknown":{"private-canary":1,"private-canary":2}}', "duplicate_key"),
    ('{"title":"a","\\u0074itle":"b","markets":[]}', "duplicate_key"),
    ('{"private-canary":' + '[' * 34 + '0' + ']' * 34 + '}', "invalid_json"),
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
    '{"title":true,"markets":[]}', '{"title":1.0,"markets":[]}',
    '{"title":1,"markets":[]}', '{"title":[],"markets":[]}',
    '{"title":"a","markets":null}', '{"title":"a","markets":{}}',
    '{"title":"a","markets":false}',
    '{"title":"a","markets":[],"ordinal":true}',
    '{"title":"a","markets":[],"id":1.0}',
    '{"title":"a","markets":[],"extra":0}',
    '{"title":null,"markets":[]}', '{"title":"","markets":[]}',
    '{"title":"a"}', '{"markets":[]}',
    '{"title":"a","markets":[{"id":7,"label":42}]}',
    '{"title":"a","markets":[{"id":false,"label":"a"}]}',
    '{"title":"a","markets":[{"id":2.0,"label":"a"}]}',
    '{"title":"a","markets":[{"id":"7","label":"a"}]}',
    '{"title":"a","markets":[{"id":0,"label":"a"}]}',
    '{"title":"a","markets":[{"id":7,"label":"a"}],'
    '"kind":"unknown"}',
])
def test_rejects_schema_when_types_or_required_fields_are_invalid(text: str) -> None:
    # Given strict single-parent schema violations that permissive coercion could accept.
    prepared = observation()
    # When validating the decoded document.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then schema failure is distinguished from correspondence and label checks.
    assert raised.value.detail.stage == "schema"
    assert raised.value.detail.failure_code == "schema_invalid"


@pytest.mark.parametrize("location", ["root", "market", "title-only"])
def test_sanitizes_location_when_unknown_schema_keys_are_private(location: str) -> None:
    # Given an extra field at each object level, with no raw input allowed in reporting.
    prepared = observation(labels=()) if location == "title-only" else observation()
    text = reply(prepared)
    needle = '"id":7' if location == "market" else '"title":'
    if location != "market":
        needle += json.dumps(prepared.title)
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


@pytest.mark.parametrize("children", [
    [], [7], [2], [7, 2, 11], [2, 7], [7, 7], [2, 2], [1, 2], [7, 10**100], [7, 11],
])
def test_rejects_correspondence_when_ordered_ids_differ(children: list[int]) -> None:
    # Given missing, extra, duplicate, reordered or invented ordinals.
    prepared = observation()
    text = json.dumps({"title": "P", "markets": [
        {"id": child, "label": "C"} for child in children
    ]})
    # When matching against the exact frozen request sequence, before label validation.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then the entire patch fails, including noncontiguous child IDs becoming display positions.
    assert raised.value.detail.stage == "correspondence"
    assert raised.value.detail.failure_code == "item_mismatch"
    assert raised.value.detail.field == "markets"


def test_rejects_reparenting_when_reply_is_valid_for_another_parent() -> None:
    # Given one parent's complete reply offered to a different, title-only parent.
    prepared = replace(observation(), ordinal=2, children=())
    text = reply(observation())
    # When matching the response against its current parent, without global ID reuse.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then global ID membership cannot substitute for parent correspondence.
    assert raised.value.detail.failure_code == "item_mismatch"
    assert raised.value.detail.parent_slot == 2


def test_reports_coordinates_when_json_syntax_fails() -> None:
    # Given syntax invalid on a known line and column, without sensitive text in the error.
    prepared = observation()
    # When decoding the complete document.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, '{\n"title": "P",\n"markets": @private-canary\n}')
    # Then only safe coordinates survive.
    assert (raised.value.detail.json_line, raised.value.detail.json_column) == (3, 12)
    assert str(raised.value) == "Polymarket summary shortening failed"


def test_reports_original_parent_slot_when_schema_child_id_is_two() -> None:
    # Given a type error at child position 2, under original parent ordinal 7.
    prepared = replace(observation(), ordinal=7)
    text = reply(prepared).replace('"id":2,"label":', '"id":true,"label":', 1)
    # When reporting the schema location.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then the original parent slot and local child position survive sanitized reporting.
    assert (raised.value.detail.parent_slot, raised.value.detail.child_slot) == (7, 2)
    assert raised.value.detail.field == "id"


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
