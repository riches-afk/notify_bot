from datetime import UTC, datetime
from decimal import Decimal

import pytest

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import GenericSummary, MarketSummary, ProbabilityQuote
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    option_market,
    quoted_market,
)


def test_retains_provenance_when_recovered_unknown_has_unrenderable_eligible_children() -> None:
    # Given a raw scalar, an unnamed quoted child and a surviving child with no supplied ID.
    document: JsonValue = [{**binary_parent(), "markets": [
        False, {**quoted_market("unnamed"), "question": None},
        {**quoted_market(), "id": None, "volume24hr": "bad-volume"},
    ]}]
    # When the actual preparation path assembles the generic summary.
    page = prepare_page(document, now=datetime(2026, 11, 26, tzinfo=UTC))
    # Then eligible count precedes display filtering and the selected original slot is retained.
    assert page.parse_fallbacks == (1,)
    assert page.parents[0].details == GenericSummary(
        "unknown", (MarketSummary(3, None, "Will the signal arrive?",
                                  ProbabilityQuote("Yes", Decimal("0.255")), False),),
        3, 2, 120.5, "signal-arrival",
    )


@pytest.mark.parametrize("bad_child", [False, {"question": []}, {"outcomes": []}])
def test_refuses_binary_promotion_when_original_multi_market_structure_is_unreadable(
    bad_child: JsonValue,
) -> None:
    # Given one intact option beside a structurally unreadable original sibling.
    document: JsonValue = [categorical_parent([
        bad_child, option_market("blue", "Blue", ("0.3", "0.7")),
    ])]
    # When prepared without deleting original children.
    page = prepare_page(document, now=datetime(2026, 11, 26, tzinfo=UTC))
    # Then neither categorical nor singleton binary can replace the original unknown structure.
    details = page.parents[0].details
    assert isinstance(details, GenericSummary)
    assert (details.kind, details.total_markets, details.eligible_markets) == ("unknown", 2, 1)
    assert details.markets == (MarketSummary(
        2, "blue", "Will the selected color be Blue?",
        ProbabilityQuote("Yes", Decimal("0.3")), False,
    ),)


@pytest.mark.parametrize("fields", [{"active": False}, {"closed": True}, {"archived": True}])
def test_keeps_recognized_kind_empty_when_parent_status_disallows_details(
    fields: WireObject,
) -> None:
    # Given a proven categorical family on an explicitly unavailable parent.
    document: JsonValue = [{**categorical_parent([
        option_market("red", "Red", ("0.7", "0.3")),
        option_market("other", "Other", ("0.8", "0.2")),
    ]), **fields}]
    # When prepared.
    page = prepare_page(document, now=datetime(2026, 11, 26, tzinfo=UTC))
    # Then no detail is selected; exact original/eligible counts and recognized type survive.
    assert page.parents[0].details == GenericSummary(
        "categorical", (), 2, 2, 90.5, "selected-color",
    )
    assert page.parse_fallbacks == ()


def test_selects_named_other_when_original_group_has_an_actual_other_option() -> None:
    # Given a named Other with the highest actual Yes quote and no invented complement.
    document: JsonValue = [categorical_parent([
        option_market("red", "Red", ("0.1", "0.9")),
        option_market("other", "Other", ("0.8", "0.1")),
    ])]
    # When prepared.
    page = prepare_page(document, now=datetime(2026, 11, 26, tzinfo=UTC))
    # Then raw non-normalized probabilities and original IDs/order remain inspectable.
    details = page.parents[0].details
    assert isinstance(details, GenericSummary)
    assert details.kind == "categorical"
    assert details.markets == (
        MarketSummary(2, "other", "Other", ProbabilityQuote("Yes", Decimal("0.8")), False),
        MarketSummary(1, "red", "Red", ProbabilityQuote("Yes", Decimal("0.1")), False),
    )


def test_orders_exact_prices_when_categorical_quotes_exceed_decimal_context_precision() -> None:
    # Given distinct high-precision quotes and a true tie in original API order.
    higher = "0.600000000000000000000000000001"
    document: JsonValue = [categorical_parent([
        option_market("lower", "Red", ("0.6", "0.4")),
        option_market("higher", "Blue", (higher, "0.4")),
        option_market("tied", "Green", (higher, "0.4")),
    ])]
    # When the production preparation boundary selects categorical representatives.
    page = prepare_page(document, now=datetime(2026, 11, 26, tzinfo=UTC))
    # Then comparison preserves every supplied digit and true ties retain original order.
    details = page.parents[0].details
    assert isinstance(details, GenericSummary)
    assert details.kind == "categorical"
    assert [(market.id, market.quote.price) for market in details.markets] == [
        ("higher", Decimal(higher)), ("tied", Decimal(higher)), ("lower", Decimal("0.6")),
    ]


@pytest.mark.parametrize(("description", "kind"), [
    ("The selected color is either Red or Blue.", "categorical"),
    ("The rules repeat Red Red and Blue Blue.", "unknown"),
])
def test_checks_common_rules_when_identical_descriptions_mention_each_option(
    description: str, kind: str,
) -> None:
    # Given identical common rules mentioning each option once or repeating its own span.
    parent = categorical_parent([
        option_market("red", "Red", ("0.2", "0.8")),
        option_market("blue", "Blue", ("0.7", "0.3")),
    ])
    markets = parent["markets"]
    assert isinstance(markets, list)
    for child in markets:
        assert isinstance(child, dict)
        child["description"] = description
    # When original description equality is evaluated beside verified-span consistency.
    details = prepare_page([parent], now=datetime(2026, 11, 26, tzinfo=UTC)).parents[0].details
    # Then exact common rules recognize the group, while repeated own spans remain unsupported.
    assert isinstance(details, GenericSummary)
    assert details.kind == kind
    assert [(market.id, market.quote.price) for market in details.markets] == (
        [("blue", Decimal("0.7")), ("red", Decimal("0.2"))] if kind == "categorical"
        else [("red", Decimal("0.2")), ("blue", Decimal("0.7"))]
    )
