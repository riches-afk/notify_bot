from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from relay_engine.domain.polymarket_types import MarketSummary, ProbabilityQuote
from tests.sources.polymarket_date_fixture import children, date_parent, date_summary
from tests.sources.polymarket_summary_fixture import WireObject


@pytest.mark.parametrize("month", [
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
])
@pytest.mark.parametrize("style", ["full-first", "short-first", "full-last", "short-last"])
def test_recognizes_english_dates_when_month_and_year_are_explicit(month: str, style: str) -> None:
    # Given every full/three-letter English month in each bounded order.
    name = month[:3] if style.startswith("short") else month
    deadlines = tuple(f"{name} {day}, 2027 UTC" if style.endswith("first")
                      else f"{day} {name} 2027 UTC" for day in (1, 2))
    # When the original parent is prepared at a fixed aware time.
    summary = date_summary(date_parent(deadlines))
    # Then both exact original nodes and their actual prices survive.
    assert summary.kind == "date_ladder"
    assert [(m.id, m.ordinal, m.quote.price) for m in summary.markets] == [
        ("date-1", 1, Decimal("0.1")), ("date-2", 2, Decimal("0.2")),
    ]


@pytest.mark.parametrize("deadline", [
    "2027-01-01 UTC", "2027-01-01T00:00Z", "2027-01-01T00:00:01Z",
    "2027-01-01T00:00:01.123456Z", "2027-01-01T01:00+01:00",
    "2026-12-31T19:00:01.1-05:00", "2027-01-01T00:00:00+00:00",
])
@pytest.mark.parametrize("verb", ["happen", "occur", "start", "begin", "end", "launch", "complete"])
def test_recognizes_bounded_grammar_when_deadline_is_absolute(deadline: str, verb: str) -> None:
    # Given exact occurrence verbs with a literal subject containing a fixed number.
    timestamp = "T" in deadline.removesuffix(" UTC")
    later = "2028-01-01T00:00Z" if timestamp else "2028-01-01 UTC"
    parent = date_parent((later, deadline), "BeFoRe", verb.upper())
    for child in children(parent):
        child["question"] = str(child["question"]).replace("Will the signal", "wIlL Signal 42")
    # When normalized grammar keywords are compared without changing literal text.
    summary = date_summary(parent)
    # Then selection follows semantic time, with full original headings and real quotes.
    assert summary.kind == "date_ladder"
    assert summary.markets == tuple(MarketSummary(
        ordinal, f"date-{ordinal}", f"wIlL Signal 42 {verb.upper()} BeFoRe {value}?",
        ProbabilityQuote("Yes", Decimal(ordinal) / 10), False,
    ) for ordinal, value in ((2, deadline), (1, later)))


@pytest.mark.parametrize("boundary", [
    ("by", "2026-12-31 UTC", False), ("before", "2027-01-01 UTC", False),
    ("by", "2027-01-01T00:00Z", True), ("before", "2027-01-01T00:00Z", False),
])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_expires_exactly_when_operator_and_scale_define_the_boundary(
    boundary: tuple[str, str, bool], delta: int,
) -> None:
    # Given a node straddling midnight by one microsecond and a later sibling.
    operator, deadline, at_boundary = boundary
    later = ("2028-01-01T00:00Z" if "T" in deadline.removesuffix(" UTC")
             else "2028-01-01 UTC")
    now = datetime(2027, 1, 1, tzinfo=UTC) + timedelta(microseconds=delta)
    # When observed before, at or after its exact expiration boundary.
    summary = date_summary(date_parent((deadline, later), operator), now)
    # Then timestamp by alone includes equality; calendar cutoffs are exclusive.
    expected = ["date-1", "date-2"] if delta < 0 or delta == 0 and at_boundary else ["date-2"]
    assert (summary.kind, [m.id for m in summary.markets]) == ("date_ladder", expected)
    assert summary.eligible_markets == 2


def test_selects_nearest_three_when_cross_year_nodes_are_unordered_and_partly_unusable() -> None:
    # Given raw order different from dates, an expired node, inactive and quote-defective nodes.
    parent = date_parent(("2027-01-04 UTC", "2026-12-30 UTC", "2027-01-01 UTC",
                          "2027-01-02 UTC", "2027-01-03 UTC", "2026-12-31 UTC"))
    markets = children(parent)
    markets[0]["active"] = False
    markets[3]["outcomePrices"] = "bad-price"
    markets[2]["outcomes"] = ["No", " yEs "]
    markets[2]["outcomePrices"] = ["0.01", "0.3"]
    # When observation is on the final calendar day of the year.
    summary = date_summary(parent, datetime(2026, 12, 31, 12, tzinfo=UTC))
    # Then the nearest usable dates keep raw ordinals, supplied labels and unaltered prices.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == ("date_ladder", 6, 4)
    assert [(m.id, m.ordinal, m.quote) for m in summary.markets] == [
        ("date-6", 6, ProbabilityQuote("Yes", Decimal("0.6"))),
        ("date-3", 3, ProbabilityQuote("yEs", Decimal("0.3"))),
        ("date-5", 5, ProbabilityQuote("Yes", Decimal("0.5"))),
    ]


def test_keeps_empty_date_kind_when_every_original_node_has_expired() -> None:
    # Given two fully quoted original date nodes in the past.
    parent = date_parent(("2024-02-29 UTC", "2025-01-01 UTC"))
    # When observed after both cutoffs.
    summary = date_summary(parent)
    # Then unknown fallback must not revive expired quotes.
    assert (summary.kind, summary.markets, summary.eligible_markets) == ("date_ladder", (), 2)


@pytest.mark.parametrize("fields", [
    {"active": False}, {"closed": True}, {"archived": True}, {"acceptingOrders": False},
    {"outcomePrices": None}, {"outcomePrices": [None, "0.1"]},
    {"outcomePrices": "bad-price"}, {"outcomePrices": [True, "0.1"]},
])
def test_retains_date_family_when_only_one_original_node_is_usable(fields: WireObject) -> None:
    # Given unavailable status or quotes on one original node and no supplied ID on its sibling.
    parent = date_parent()
    markets = children(parent)
    markets[0].update(fields)
    markets[1].update({"id": None, "negRisk": False})
    # When structure is recognized before eligibility.
    summary = date_summary(parent)
    # Then one actual quote remains a date ladder with original provenance.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == ("date_ladder", 2, 1)
    assert summary.markets == (MarketSummary(
        2, None, "Will the signal happen by 2027-01-01 UTC?",
        ProbabilityQuote("Yes", Decimal("0.2")), False,
    ),)
