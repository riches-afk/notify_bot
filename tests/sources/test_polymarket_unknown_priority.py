from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from unittest import IsolatedAsyncioTestCase

import pytest

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import GenericSummary
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    digest_text,
    option_market,
    quoted_market,
)

_NOW: Final = datetime(2026, 12, 3, tzinfo=UTC)


class PolymarketUnknownPrioritySourceTests(IsolatedAsyncioTestCase):
    async def test_prioritizes_yes_prices_when_fed_questions_remain_unknown(self) -> None:
        # Given shared group/rules but option labels absent from the original questions.
        rows: tuple[tuple[str, str, str, tuple[str, str], float], ...] = (
            ("cut50+", "50+ bps decrease", "decrease interest rates by 50+ bps",
             ("0.0005", "0.9995"), 845626.595),
            ("cut25", "25 bps decrease", "decrease interest rates by 25 bps",
             ("0.0005", "0.9995"), 1741895.4419999996),
            ("nochange", "No change", "leave interest rates unchanged",
             ("0.0085", "0.9915"), 1264310.379566),
            ("hike25", "25 bps increase", "increase interest rates by 25 bps",
             ("0.9515", "0.0485"), 708972.494649),
            ("hike50+", "50+ bps increase", "increase interest rates by 50+ bps",
             ("0.0375", "0.9625"), 804362.0987839999),
        )
        markets: list[JsonValue] = [
            {**option_market(identifier, label, prices),
             "question": f"Will the Fed {action} at its December 2026 meeting?",
             "description": "This market resolves according to the Fed's target rate decision.",
             "negRiskMarketID": "fed-decision", "volume24hr": volume}
            for identifier, label, action, prices, volume in rows
        ]
        parent: WireObject = {
            **categorical_parent(markets), "title": "Fed decision in December 2026",
            "slug": "fed-decision", "negRiskMarketID": "fed-decision",
        }
        # When the real source prepares and renders the observation.
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                observation = await source.fetch_observation(None)
        # Then preserve unknown/full questions and select only the three highest Yes prices.
        plan = observation.render_plan
        assert plan is not None
        self.assertEqual(plan.parents[0].kind, "unknown")
        text = digest_text(observation.original_batch)
        self.assertEqual([line for line in text.splitlines() if line.startswith("- ")], [
            "- Will the Fed increase interest rates by 25 bps at its December 2026 meeting?"
            " \u2014 95.15%",
            "- Will the Fed increase interest rates by 50+ bps at its December 2026 meeting?"
            " \u2014 3.75%",
            "- Will the Fed leave interest rates unchanged at its December 2026 meeting?"
            " \u2014 0.85%",
        ])
        self.assertIn("Mkts\uff1a3/5", text)


def test_ranks_actual_yes_when_outcomes_are_normalized_and_reversed() -> None:
    # Given No is both index zero and the larger quote on the least likely child.
    document: JsonValue = [{**binary_parent(), "markets": [
        {**quoted_market("unlikely", "Will the bell ring?"),
         "outcomes": '[" nO ", " yEs "]', "outcomePrices": ["0.95", "0.05"],
         "volume24hr": 100},
        {**quoted_market("middle", "Will the gate open?", ("0.3", "0.7")),
         "volume24hr": 10},
        {**quoted_market("likely", "Will the light flash?"),
         "outcomes": ["NO", "yes"], "outcomePrices": ["0.2", "0.8"],
         "volume24hr": 0},
    ]}]
    # When the public preparation boundary chooses unknown representatives.
    details = prepare_page(document, now=_NOW).parents[0].details
    # Then neither the maximum outcome nor index zero can stand in for Yes.
    assert isinstance(details, GenericSummary)
    assert details.kind == "unknown"
    assert [(market.id, market.quote.price) for market in details.markets] == [
        ("likely", Decimal("0.8")), ("middle", Decimal("0.3")),
        ("unlikely", Decimal("0.05")),
    ]


@pytest.mark.parametrize("leading_volume", [0.0, None])
def test_prioritizes_price_when_higher_yes_has_lower_or_missing_volume(
    leading_volume: float | None,
) -> None:
    # Given the busiest child would displace the leader if volume won or capped candidates.
    document: JsonValue = [{**binary_parent(), "markets": [
        {**quoted_market("busy", "Will the bell ring?", ("0.1", "0.9")),
         "volume24hr": 1000000},
        {**quoted_market("third", "Will the gate open?", ("0.7", "0.3")),
         "volume24hr": 3},
        {**quoted_market("leader", "Will the light flash?", ("0.9", "0.1")),
         "volume24hr": leading_volume},
        {**quoted_market("runner", "Will the signal arrive?", ("0.8", "0.2")),
         "volume24hr": 2},
    ]}]
    # When all eligible quotes reach public preparation.
    details = prepare_page(document, now=_NOW).parents[0].details
    # Then probability decides the top three before volume can break any tie.
    assert isinstance(details, GenericSummary)
    assert details.kind == "unknown"
    assert [market.id for market in details.markets] == ["leader", "runner", "third"]


@pytest.mark.parametrize(("volumes", "expected"), [
    ((None, 0, None), ("1", "0", "2")),
    ((10, 30, 50, 30, 30), ("2", "1", "3")),
])
def test_breaks_price_ties_when_volumes_are_known_missing_or_equal(
    volumes: tuple[float | None, ...], expected: tuple[str, ...],
) -> None:
    # Given equal Yes prices with missing/zero volumes or a volume tie across the cutoff.
    markets: list[JsonValue] = [
        {**quoted_market(str(index), f"Will signal {index} arrive?", ("0.6", "0.4")),
         "volume24hr": volume}
        for index, volume in enumerate(volumes)
    ]
    # When prepared without any categorical or ladder evidence.
    details = prepare_page([{**binary_parent(), "markets": markets}], now=_NOW).parents[0].details
    # Then known volumes precede missing, larger volumes win, and original ties stay stable.
    assert isinstance(details, GenericSummary)
    assert details.kind == "unknown"
    assert tuple(market.id for market in details.markets) == expected


@pytest.mark.parametrize(("original", "expected"), [
    pytest.param(
        {**quoted_market("original", "Which alarm sounds?"), "outcomes": ["Up", "Down"],
         "outcomePrices": ["0.6", "0.4"], "volume24hr": 250},
        ("busy", "original", "middle"), id="eligible-nonbinary",
    ),
    pytest.param(
        {**quoted_market("original"), "outcomes": ["Yes", "No", "Maybe"],
         "outcomePrices": ["0.6", "0.3", "0.1"], "active": False},
        ("busy", "middle", "probable"), id="ineligible-nonbinary",
    ),
    pytest.param(
        {**quoted_market("original"), "outcomes": None},
        ("busy", "middle", "probable"), id="unconfirmed-outcomes",
    ),
    pytest.param(
        {**quoted_market("original"), "description": [], "active": False},
        ("busy", "middle", "probable"), id="ineligible-unconfirmed-structure",
    ),
    pytest.param(False, ("busy", "middle", "probable"), id="unreadable-original"),
])
def test_retains_whole_parent_volume_order_when_any_original_lacks_confirmed_yes_no(
    original: JsonValue, expected: tuple[str, ...],
) -> None:
    # Given one unsupported original beside binary quotes with opposing price/volume ranks.
    document: JsonValue = [{**binary_parent(), "markets": [
        {**quoted_market("busy", "Will the bell ring?", ("0.1", "0.9")),
         "volume24hr": 300},
        original,
        {**quoted_market("middle", "Will the gate open?", ("0.4", "0.6")),
         "volume24hr": 200},
        {**quoted_market("probable", "Will the light flash?", ("0.9", "0.1")),
         "volume24hr": 100},
    ]}]
    # When original evidence gates the entire parent before candidate filtering.
    details = prepare_page(document, now=_NOW).parents[0].details
    # Then every selected child follows legacy volume order, including eligible nonbinary ones.
    assert isinstance(details, GenericSummary)
    assert details.kind == "unknown"
    assert tuple(market.id for market in details.markets) == expected


@pytest.mark.parametrize("fields", [
    {"active": False}, {"outcomePrices": None}, {"outcomePrices": [None, "0.01"]},
])
def test_keeps_probability_order_when_unselectable_sibling_has_valid_yes_no_structure(
    fields: WireObject,
) -> None:
    # Given an unavailable binary sibling whose high Yes quote must never become selected.
    document: JsonValue = [{**binary_parent(), "markets": [
        {**quoted_market("hidden", "Will the alarm sound?", ("0.99", "0.01")),
         "volume24hr": 1000, **fields},
        {**quoted_market("busy", "Will the bell ring?", ("0.1", "0.9")),
         "volume24hr": 300},
        {**quoted_market("leader", "Will the gate open?", ("0.8", "0.2")),
         "volume24hr": 10},
        {**quoted_market("runner", "Will the light flash?", ("0.7", "0.3")),
         "volume24hr": 20},
    ]}]
    # When preparation separates original binary structure from selection eligibility.
    details = prepare_page(document, now=_NOW).parents[0].details
    # Then all original slots remain counted while only eligible quotes use probability order.
    assert isinstance(details, GenericSummary)
    assert (details.kind, details.total_markets, details.eligible_markets) == ("unknown", 4, 3)
    assert [market.id for market in details.markets] == ["leader", "runner", "busy"]
