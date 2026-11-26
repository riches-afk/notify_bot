import json
from decimal import Decimal

import pytest

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_parsing import parse_parent
from relay_engine.domain.polymarket_types import ParsedParent, ProbabilityQuote
from tests.sources.polymarket_parsing_fixture import quoted_market


@pytest.mark.parametrize("encoded_labels", [False, True])
@pytest.mark.parametrize("encoded_prices", [False, True])
def test_preserves_actual_yes_quote_when_arrays_use_either_encoding(
    encoded_labels: bool, encoded_prices: bool,
) -> None:
    # Given reversed, mixed-case labels and prices that deliberately do not sum to one.
    labels: list[JsonValue] = [" nO ", " yEs "]
    prices: list[JsonValue] = [0.1234567890123456, "0.70000000000000000001"]
    market = quoted_market({
        "outcomes": json.dumps(labels) if encoded_labels else labels,
        "outcomePrices": json.dumps(prices) if encoded_prices else prices,
    })
    # When the actual parser consumes the parent.
    parent = parse_parent({"markets": [market]})
    # Then order, supplied display labels and exact Decimal quotes survive.
    assert isinstance(parent, ParsedParent)
    child = parent.markets[0]
    assert child.structure is not None
    assert child.structure.yes_index == 1
    assert child.quotes == (
        ProbabilityQuote("nO", Decimal("0.1234567890123456")),
        ProbabilityQuote("yEs", Decimal("0.70000000000000000001")),
    )
    assert parent.eligible_markets == 1 and not parent.has_parse_defects


def test_normalizes_identity_when_labels_have_unicode_and_surrounding_space() -> None:
    # Given decomposed display text; normalization must not rewrite its supplied spelling.
    market = quoted_market({"outcomes": [" Cafe\u0301 ", "OTHER"]})
    # When parsed.
    parent = parse_parent({"markets": [market]})
    # Then identity uses NFC/casefold but display remains the supplied trimmed label.
    assert isinstance(parent, ParsedParent)
    structure = parent.markets[0].structure
    assert structure is not None
    assert [(label.display, label.identity) for label in structure.outcomes] == [
        ("Cafe\u0301", "caf\u00e9"), ("OTHER", "other"),
    ]
    assert structure.yes_index is None


@pytest.mark.parametrize("labels", [
    ["Yes", "yes"], ["Caf\u00e9", "Cafe\u0301"], [" A ", "a"], ["", "No"],
    [" ", "No"], [True, "No"], [1, "No"], [None, "No"], [[], "No"],
    ["Yes"], [], '"[\\"Yes\\",\\"No\\"]"', "{}", "null", "true", "12",
    "broken-json", {}, 42, True,
])
def test_keeps_healthy_sibling_when_outcome_structure_is_malformed(labels: JsonValue) -> None:
    # Given a structural defect followed by a fully quoted child.
    bad = quoted_market({"outcomes": labels})
    # When parsed independently.
    parent = parse_parent({"markets": [bad, quoted_market()]})
    # Then the bad original is represented and the sibling retains its quotes and ordinal.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2
    assert [child.ordinal for child in parent.markets] == [1, 2]
    assert parent.markets[0].structure is None
    assert parent.markets[0].quotes is None
    assert "outcomes" in parent.markets[0].issues
    assert parent.markets[1].quotes == (
        ProbabilityQuote("Yes", Decimal("0.63")), ProbabilityQuote("No", Decimal("0.34")),
    )
    assert parent.eligible_markets == 1 and parent.has_parse_defects


@pytest.mark.parametrize("prices", [
    [True, "0.2"], ["0.2", False], ["NaN", "0.2"], ["Infinity", "0.2"],
    ["-Infinity", "0.2"], [float("nan"), 0.2], [float("inf"), 0.2],
    [float("-inf"), 0.2], ["-0.001", "0.2"], ["1.001", "0.2"],
    [-0.001, 0.2], [0.2, 1.001], ["bad", "0.2"], ["", "0.2"],
    [{}, "0.2"], [[], "0.2"], [], ["0.2"], ["0.2", "0.3", "0.4"],
    "broken-json", "{}", "null", '"[0.2,0.3]"', "true", "0.5", {}, 1, True,
    "[NaN, 0.2]", "[Infinity, 0.2]", "[-Infinity, 0.2]", "[1e999, 0.2]",
    [None, "bad"], [None],
])
def test_retains_structure_when_prices_have_a_parse_defect(prices: JsonValue) -> None:
    # Given a quote defect, including defects alongside nulls, with a healthy sibling.
    bad = quoted_market({"outcomePrices": prices})
    # When parsed.
    parent = parse_parent({"markets": [bad, quoted_market()]})
    # Then complete structure survives without any partial or synthesized quote.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 1
    assert parent.markets[0].structure == parent.markets[1].structure
    assert parent.markets[0].quotes is None
    assert parent.markets[0].issues == ("outcomePrices",)
    assert parent.markets[1].ordinal == 2
    assert parent.markets[1].quotes is not None


@pytest.mark.parametrize("fields", [
    {"outcomePrices": None}, {"outcomePrices": [None, "0.2"]},
    {"outcomePrices": '["0.2", null]'}, {"outcomes": None},
])
def test_reports_unavailable_without_defect_when_arrays_or_prices_are_null(
    fields: dict[str, JsonValue],
) -> None:
    # Given unavailable data beside a healthy child.
    market = quoted_market(fields)
    # When parsed.
    parent = parse_parent({"markets": [market, quoted_market()]})
    # Then absence is distinct from a defect and cannot erase the raw child.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 1
    assert parent.markets[0].quotes is None
    assert parent.markets[0].issues == () and not parent.has_parse_defects


@pytest.mark.parametrize("field", ["outcomes", "outcomePrices"])
def test_retains_unavailable_original_when_array_is_missing(field: str) -> None:
    # Given an omitted array, not malformed encoded data.
    market = quoted_market()
    del market[field]
    # When parsed.
    parent = parse_parent({"markets": [market, quoted_market()]})
    # Then the original ordinal remains and missing data is not reported as malformed.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 1
    assert parent.markets[0].quotes is None and parent.markets[0].issues == ()


@pytest.mark.parametrize("bad", [None, True, 12, "child", []])
def test_keeps_original_slot_when_child_is_not_an_object(bad: JsonValue) -> None:
    # Given an unreadable child and a healthy original second child.
    document: dict[str, JsonValue] = {"markets": [bad, quoted_market()]}
    # When parsed.
    parent = parse_parent(document)
    # Then downstream family checks still see the unreadable original slot.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2
    assert [child.ordinal for child in parent.markets] == [1, 2]
    assert parent.markets[0].structure is None and parent.markets[0].issues == ("market",)
    assert parent.markets[1].quotes is not None and parent.eligible_markets == 1


@pytest.mark.parametrize("fields", [
    {"question": []}, {"description": {}}, {"groupItemTitle": 42},
    {"negRisk": "true"}, {"negRiskMarketID": []},
])
def test_preserves_quote_eligibility_when_structure_field_is_malformed(
    fields: dict[str, JsonValue],
) -> None:
    # Given a structural field defect, not a quote defect.
    market = quoted_market(fields)
    # When parsed.
    parent = parse_parent({"markets": [market, quoted_market()]})
    # Then the unreadable structure remains explicit while independent quotes survive.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 2
    assert parent.markets[0].structure is None
    assert parent.markets[0].quotes == parent.markets[1].quotes
    assert parent.has_parse_defects


@pytest.mark.parametrize("labels, expected", [
    (["Yes", "No", "Other"], None), (["No", "Yes"], 1),
    (["Yesterday", "No"], None), (["Yes", "Never"], None),
])
def test_identifies_yes_index_when_exact_normalized_pair_is_present(
    labels: list[JsonValue], expected: int | None,
) -> None:
    # Given distinct labels, which need not be binary.
    market = quoted_market({"outcomes": labels, "outcomePrices": ["0.2"] * len(labels)})
    # When parsed.
    parent = parse_parent({"markets": [market]})
    # Then only the complete Yes/No pair has a Yes index.
    assert isinstance(parent, ParsedParent)
    assert parent.markets[0].structure is not None
    assert parent.markets[0].structure.yes_index == expected


def test_preserves_endpoints_when_prices_are_json_numbers_or_decimal_strings() -> None:
    # Given complete quotes at both endpoints and a small value.
    market = quoted_market({
        "outcomes": ["Impossible", "Certain", "Tiny"], "outcomePrices": [0, 1, "0.00001"],
    })
    # When parsed.
    parent = parse_parent({"markets": [market]})
    # Then the actual values survive without normalization to a probability sum.
    assert isinstance(parent, ParsedParent)
    assert parent.markets[0].quotes == (
        ProbabilityQuote("Impossible", Decimal(0)), ProbabilityQuote("Certain", Decimal(1)),
        ProbabilityQuote("Tiny", Decimal("0.00001")),
    )


def test_preserves_encoded_precision_when_prices_are_json_number_tokens() -> None:
    # Given undecoded numeric tokens whose precision must not pass through a binary float.
    market = quoted_market({"outcomePrices": "[0.123456789012345678901234, 1e-30]"})
    # When the parser decodes only this child price array.
    parent = parse_parent({"markets": [market]})
    # Then Decimal values retain the supplied numeric precision.
    assert isinstance(parent, ParsedParent)
    assert parent.markets[0].quotes == (
        ProbabilityQuote("Yes", Decimal("0.123456789012345678901234")),
        ProbabilityQuote("No", Decimal("1e-30")),
    )
