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


MIXED_TEXT: Final = """Polymarket · TOP 10

01 · Signal arrival (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：1/1
- Will the signal arrive? — 25.50%

02 · Selected color (https://polymarket.com/event/selected-color)
Vol：90.5 · Mkts：3/5
- Red — 60.00%
- Green — 60.00%
- Blue — 40.00%

03 · Signal deadlines (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：3/6
- Will the signal happen by 2026-12-31 UTC? — 60.00%
- Will the signal happen by 2027-01-01 UTC? — 30.00%
- Will the signal happen by 2027-01-03 UTC? — 50.00%

04 · Signal thresholds (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：3/7
- Will Signal 42 be above $300k by 2027-01-01 UTC? — 60.00%
- Will Signal 42 be above $400k by 2027-01-01 UTC? — 50.00%
- Will Signal 42 be above $700k by 2027-01-01 UTC? — 70.00%

05 · Recovered signal questions (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：3/5
- Which signal arrives? — Light 70.00%
- Will the bell ring? — 61.00%
- Will the gate open? — 90.00%

06 · Duplicate market exclusions (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：1/3
- Which channel opens? — Light 70.00%

07 · Expired signal deadlines (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：0/2

08 · Thresholds without quotes (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：0/2

09 · Closed parent retains its full title (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：0/1

10 · Final parent: complete title, original rank (https://polymarket.com/event/signal-arrival)
Vol：120.5 · Mkts：0/0"""
