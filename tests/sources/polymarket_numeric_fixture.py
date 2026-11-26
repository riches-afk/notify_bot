"""Synthetic numeric thresholds; the fixed observation is after every test window."""

from datetime import UTC, datetime
from decimal import Decimal

from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import GenericSummary
from tests.sources.polymarket_summary_fixture import WireObject, binary_parent, quoted_market


def numeric_parent(
    quantities: tuple[str, ...] = ("100", "200"), predicate: str = "be above",
    window: str = "by 2027-01-01 UTC",
) -> WireObject:
    return {
        **binary_parent(), "id": "numeric", "title": "Signal thresholds", "markets": [
            quoted_market(f"numeric-{index}", f"Will Signal 42 {predicate} {quantity} {window}?",
                          (str(Decimal(index) / 10), "0.01"))
            for index, quantity in enumerate(quantities, 1)
        ],
    }


def numeric_summary(parent: WireObject) -> GenericSummary:
    details = prepare_page([parent], now=datetime(2030, 1, 1, tzinfo=UTC)).parents[0].details
    assert isinstance(details, GenericSummary)
    return details
