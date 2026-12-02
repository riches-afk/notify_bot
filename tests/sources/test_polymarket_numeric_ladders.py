from decimal import Decimal

import pytest

from relay_engine.domain.polymarket_types import MarketSummary, ProbabilityQuote
from tests.sources.polymarket_date_fixture import children
from tests.sources.polymarket_numeric_fixture import numeric_parent, numeric_summary
from tests.sources.polymarket_summary_fixture import WireObject


@pytest.mark.parametrize(("predicate", "temporal"), [
    (f"{verb} {operator}", temporal)
    for verb in ("be", "finish", "close")
    for operator in ("above", "over", "more than", "at least",
                     "below", "under", "less than", "at most")
    for temporal in ("on", "by")
] + [(verb, temporal) for verb in ("exceed", "fall below") for temporal in ("on", "by")]
  + [(f"{verb} {operator}", "by") for verb in ("reach", "hit")
     for operator in ("at least", "at most")])
def test_recognizes_exact_forms_when_all_original_numeric_evidence_matches(
    predicate: str, temporal: str,
) -> None:
    # Given each allowed verb/comparison/window, with keywords in mixed case.
    parent = numeric_parent(("+200.5 bps", "-100.25 bps"), predicate.upper(),
                            f"{temporal.upper()} 2027-01-01 UTC")
    # When observed after the explicit common window, without numeric expiration filtering.
    summary = numeric_summary(parent)
    # Then thresholds sort ascending, preserving full questions, labels, IDs and Decimal quotes.
    assert summary.kind == "numeric_ladder"
    assert summary.markets == tuple(MarketSummary(
        ordinal, f"numeric-{ordinal}",
        f"Will Signal 42 {predicate.upper()} {quantity} {temporal.upper()} 2027-01-01 UTC?",
        ProbabilityQuote("Yes", Decimal(price)), False,
    ) for ordinal, quantity, price in ((2, "-100.25 bps", "0.2"), (1, "+200.5 bps", "0.1")))


@pytest.mark.parametrize(("prices", "ordinals"), [
    (("0.1", "0.5", "0.2", "0.9", "0.7"), (2, 4, 5)),
    (("0.5", "0.1", "0.9", "0.2", "0.7"), (5, 3, 1)),
    (("0.1", "0.9", "0.2", "0.8", "0.51"), (4, 5, 3)),
    (("0.45", "0.45", "0.8", "0.55", "0.9"), (2, 4, 5)),
    (("0.9", "0.8", "0.5", "0.1", "0.7"), (5, 3, 1)),
    pytest.param(("0.9", "0.9", "0.6", "0.9", "0.600000000000000000000000000001"),
                 (5, 3, 1), id="precision"),
])
def test_selects_consecutive_usable_window_when_pivot_is_at_endpoint_interior_or_tied(
    prices: tuple[str, ...], ordinals: tuple[int, ...],
) -> None:
    # Given unordered thresholds and deliberately nonmonotonic actual Yes prices.
    quantities = ("500", "100", "400", "200", "300")
    parent = numeric_parent(quantities)
    for child, price in zip(children(parent), prices, strict=True):
        child.update({"outcomes": ["No", " yEs "], "outcomePrices": ["0.01", price]})
    # When the closest-to-half quote determines the bounded three-node window.
    summary = numeric_summary(parent)
    # Then exact original nodes ascend by threshold; neither quote order nor values are repaired.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == (
        "numeric_ladder", 5, 5,
    )
    assert summary.markets == tuple(MarketSummary(
        ordinal, f"numeric-{ordinal}",
        f"Will Signal 42 be above {quantities[ordinal - 1]} by 2027-01-01 UTC?",
        ProbabilityQuote("yEs", Decimal(prices[ordinal - 1])), False,
    ) for ordinal in ordinals)


def test_uses_adjacent_surviving_thresholds_when_intermediate_nodes_have_no_quotes() -> None:
    # Given two missing usable neighbors, independent original structure and an interior pivot.
    parent = numeric_parent(("700", "100", "600", "200", "500", "300", "400"))
    markets = children(parent)
    markets[2]["outcomePrices"] = None
    markets[4]["active"] = False
    markets[6]["outcomePrices"] = ["0.5", "0.9"]
    # When representative selection runs on usable nodes only.
    summary = numeric_summary(parent)
    # Then the upper neighbor is the actual next usable threshold, not an invented replacement.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == (
        "numeric_ladder", 7, 5,
    )
    assert [(m.id, m.ordinal, m.quote.price) for m in summary.markets] == [
        ("numeric-6", 6, Decimal("0.6")), ("numeric-7", 7, Decimal("0.5")),
        ("numeric-1", 1, Decimal("0.1")),
    ]


@pytest.mark.parametrize("usable", [0, 1, 2])
@pytest.mark.parametrize("fields", [
    {"active": False}, {"closed": True}, {"archived": True}, {"acceptingOrders": False},
    {"outcomePrices": None}, {"outcomePrices": [None, "0.1"]},
    {"outcomePrices": "bad-price"}, {"outcomePrices": [True, "0.1"]},
])
def test_retains_original_numeric_kind_when_zero_one_or_two_quotes_remain(
    usable: int, fields: WireObject,
) -> None:
    # Given four compatible original children whose status/quotes can be unusable independently.
    parent = numeric_parent(("100", "200", "300", "400"))
    for child in children(parent)[usable:]:
        child.update(fields)
    # When family recognition precedes quote eligibility.
    summary = numeric_summary(parent)
    # Then even an empty selection remains numeric_ladder, never unknown or a promoted binary.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == (
        "numeric_ladder", 4, usable,
    )
    assert [(m.id, m.ordinal, m.quote) for m in summary.markets] == [
        (f"numeric-{index}", index, ProbabilityQuote("Yes", Decimal(index) / 10))
        for index in range(1, usable + 1)
    ]


def test_ignores_auxiliary_ordinals_when_question_thresholds_and_deadlines_are_explicit() -> None:
    # Given nonsense ordinal/endDate metadata and an original child without a supplied ID.
    parent = numeric_parent(("200", "100"))
    markets = children(parent)
    for child in markets:
        child.update({"groupItemThreshold": [], "sortBy": {}, "endDate": False, "negRisk": False})
    markets[1]["id"] = None
    # When question-derived numeric evidence is authoritative.
    summary = numeric_summary(parent)
    # Then neither auxiliary ordering nor fabricated identity affects the selected values.
    assert (summary.kind, [(m.id, m.ordinal, m.quote.price) for m in summary.markets]) == (
        "numeric_ladder", [(None, 2, Decimal("0.2")), ("numeric-1", 1, Decimal("0.1"))],
    )


@pytest.mark.parametrize("zero", ["0", "0e1", "0e2", "0e20", "-0e3", "0.000"])
def test_prepares_numeric_page_when_valid_zero_quotes_use_exponent_notation(zero: str) -> None:
    # Given complete eligible quotes whose zero representation must not alter pivot behavior.
    parent = numeric_parent(("200", "100"))
    for child in children(parent):
        child["outcomePrices"] = [zero, "1"]
    # When real page preparation computes exact distances from one half.
    summary = numeric_summary(parent)
    # Then both original nodes remain quoted in threshold order without a page exception.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == (
        "numeric_ladder", 2, 2,
    )
    assert [(market.id, market.ordinal, market.quote) for market in summary.markets] == [
        ("numeric-2", 2, ProbabilityQuote("Yes", Decimal(zero))),
        ("numeric-1", 1, ProbabilityQuote("Yes", Decimal(zero))),
    ]
