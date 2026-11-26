"""Synthetic cumulative deadlines with distinct original quotes."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import GenericSummary
from tests.sources.polymarket_summary_fixture import WireObject, binary_parent, quoted_market

NOW: Final = datetime(2026, 1, 1, tzinfo=UTC)


def date_parent(
    deadlines: tuple[str, ...] = ("2026-12-31 UTC", "2027-01-01 UTC"),
    operator: str = "by", verb: str = "happen",
) -> WireObject:
    return {
        **binary_parent(), "id": "dates", "title": "Signal deadlines", "markets": [
            quoted_market(f"date-{index}", f"Will the signal {verb} {operator} {deadline}?",
                          (str(Decimal(index) / 10), "0.01"))
            for index, deadline in enumerate(deadlines, 1)
        ],
    }


def date_summary(parent: WireObject, now: datetime = NOW) -> GenericSummary:
    page = prepare_page([parent], now=now)
    details = page.parents[0].details
    assert isinstance(details, GenericSummary)
    return details


def children(parent: WireObject) -> list[dict[str, JsonValue]]:
    markets = parent["markets"]
    assert isinstance(markets, list)
    assert all(isinstance(child, dict) for child in markets)
    return [child for child in markets if isinstance(child, dict)]
