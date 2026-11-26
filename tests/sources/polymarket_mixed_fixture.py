"""Synthetic ten-parent page shared by durable integration and rendered evidence."""

from datetime import UTC, datetime
from typing import Final

from relay_engine.domain.models import JsonValue
from tests.sources.polymarket_date_fixture import children, date_parent
from tests.sources.polymarket_numeric_fixture import numeric_parent
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    option_market,
    quoted_market,
)

MIXED_NOW: Final = datetime(2026, 12, 31, 12, tzinfo=UTC)


def mixed_page() -> list[WireObject]:
    dates = date_parent((
        "2027-01-04 UTC", "2026-12-30 UTC", "2027-01-01 UTC", "2027-01-02 UTC",
        "2027-01-03 UTC", "2026-12-31 UTC",
    ))
    nodes = children(dates)
    nodes[0]["active"] = False
    nodes[2].update({"outcomes": ["No", " yEs "], "outcomePrices": ["0.9", "0.3"]})
    nodes[3]["outcomePrices"] = None
    numeric = numeric_parent(("$700k", "$100k", "$600k", "$200k", "$500k", "$300k", "$400k"))
    nodes = children(numeric)
    nodes[0]["outcomePrices"] = ["0.7", "0.01"]
    nodes[2]["outcomePrices"] = None
    nodes[4]["active"] = False
    nodes[6].update({"outcomes": ["No", " yEs "], "outcomePrices": ["0.9", "0.5"]})
    recovered: list[JsonValue] = [
        False, {**quoted_market("bad"), "outcomePrices": "private-price-canary{"},
        {**quoted_market("light", "Which signal arrives?", ("0.3", "0.7")),
         "outcomes": ["Sound", "Light"], "volume24hr": 12},
        {**quoted_market("zero", "Will the bell ring?", ("0.39", "0.61")),
         "outcomes": ["No", " yEs "], "volume24hr": 0},
        quoted_market("missing-volume", "Will the gate open?", ("0.9", "0.1")),
    ]
    empty_numeric = numeric_parent(("100bps", "200bps"))
    for child in children(empty_numeric):
        child["outcomePrices"] = None
    return [
        binary_parent(),
        categorical_parent([
            {**option_market("blue", "Blue", ("0.9", "0.4")), "outcomes": ["No", "Yes"]},
            option_market("red", "Red", ("0.600000000000000000000000000001", "0.1")),
            option_market("green", "Green", ("0.6", "0.01")),
            {**option_market("other", "Other", ("0.99", "0.01")), "active": False},
            {**option_market("amber", "Amber", ("0.8", "0.2")), "outcomePrices": None},
        ]),
        dates, numeric,
        {**binary_parent(), "id": "recovered", "title": "Recovered signal questions",
         "markets": recovered},
        {**binary_parent(), "id": "duplicates", "title": "Duplicate market exclusions",
         "markets": [quoted_market("dup"), quoted_market("dup"), {
             **quoted_market("survivor", "Which channel opens?", ("0.7", "0.3")),
             "outcomes": ["Light", "Sound"],
         }]},
        {**date_parent(("2026-12-29 UTC", "2026-12-30 UTC")),
         "id": "expired", "title": "Expired signal deadlines"},
        {**empty_numeric, "id": "unquoted", "title": "Thresholds without quotes"},
        {**binary_parent(), "id": "closed", "title": "Closed parent retains its full title",
         "closed": True},
        {**binary_parent(), "id": "empty", "title": "Final parent: complete title, original rank",
         "markets": []},
    ]


MIXED_TEXT: Final = """Polymarket Top 10 by 24h volume
1. Signal arrival
24h volume: 120.50
https://polymarket.com/event/signal-arrival
Will the signal arrive? (market-implied probabilities):
  Yes: 25.50%
2. Selected color
24h volume: 90.50
https://polymarket.com/event/selected-color
Markets shown: 3/5
Red (market-implied probabilities):
  Yes: 60.00%
Green (market-implied probabilities):
  Yes: 60.00%
Blue (market-implied probabilities):
  Yes: 40.00%
3. Signal deadlines
24h volume: 120.50
https://polymarket.com/event/signal-arrival
Markets shown: 3/6
Will the signal happen by 2026-12-31 UTC? (market-implied probabilities):
  Yes: 60.00%
Will the signal happen by 2027-01-01 UTC? (market-implied probabilities):
  yEs: 30.00%
Will the signal happen by 2027-01-03 UTC? (market-implied probabilities):
  Yes: 50.00%
4. Signal thresholds
24h volume: 120.50
https://polymarket.com/event/signal-arrival
Markets shown: 3/7
Will Signal 42 be above $300k by 2027-01-01 UTC? (market-implied probabilities):
  Yes: 60.00%
Will Signal 42 be above $400k by 2027-01-01 UTC? (market-implied probabilities):
  yEs: 50.00%
Will Signal 42 be above $700k by 2027-01-01 UTC? (market-implied probabilities):
  Yes: 70.00%
5. Recovered signal questions
24h volume: 120.50
https://polymarket.com/event/signal-arrival
Markets shown: 3/5
Which signal arrives? (market-implied probabilities):
  Light: 70.00%
Will the bell ring? (market-implied probabilities):
  yEs: 61.00%
Will the gate open? (market-implied probabilities):
  Yes: 90.00%
6. Duplicate market exclusions
24h volume: 120.50
https://polymarket.com/event/signal-arrival
Markets shown: 1/3
Which channel opens? (market-implied probabilities):
  Light: 70.00%
7. Expired signal deadlines
8. Thresholds without quotes
9. Closed parent retains its full title
10. Final parent: complete title, original rank"""
