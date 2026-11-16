"""Selected public 2026-11-16 records, with explicit test-only quote/status variations."""

import json
from typing import Final

from relay_engine.domain.models import JsonValue, SourceBatch, TextContent

type WireObject = dict[str, JsonValue]

GAME_DESCRIPTION: Final = (
    "In the upcoming NFL football game between Steelers and Bengals, scheduled for "
    "November 15 at 8:20PM ET:\n"
    'This market will resolve to "Steelers" if Steelers win the game.\n'
    'This market will resolve to "Bengals" if Bengals win the game.\n'
    "Overtime is included if played.\n"
    "If the game ends in a tie, this market will resolve 50-50.\n"
    "If the game is postponed, this market will remain open until the game has been completed.\n"
    "If the game is canceled entirely, with no make-up game, this market will resolve 50-50."
)
NOMINATION_DESCRIPTION: Final = (
    "This market will resolve to \u201cYes\u201d if the named individual wins and accepts the 2028 "
    "nomination of the Republican Party for U.S. president. Otherwise, this market will "
    "resolve to \u201cNo\u201d.\n\n"
    "The resolution source for this market will be a consensus of official Republican "
    "Party sources.\n\n"
    "Any replacement of the Republican nominee before election day will not change the "
    "resolution of the market."
)
NOMINATION_GROUP: Final = "0xc7d902c4f18f9cc2c6e959c7a6b3556c53ebdb60820836ba9e2890374cfea600"


def moneyline() -> WireObject:
    return {
        "id": "6248161", "question": "Steelers vs. Bengals", "description": GAME_DESCRIPTION,
        "sportsMarketType": "moneyline", "gameStartTime": "2026-11-16 01:20:00+00",
        "startDate": "2026-10-26T12:00:53Z", "endDate": "2026-11-16T01:20:00Z",
        "active": True, "closed": False, "archived": False, "acceptingOrders": True,
        "outcomes": '["Steelers", "Bengals"]', "outcomePrices": '["0.255", "0.745"]',
        "groupItemThreshold": "0", "negRisk": False,
    }


def sports_parent() -> WireObject:
    markets: list[JsonValue] = []
    for identifier, kind, period, heading, prices in (
        ("6900408", "first_half_moneyline", "first half", "1H Moneyline", '["0.23", "0.77"]'),
        ("6899176", "q1_moneyline", "first quarter", "1Q Moneyline", '["0.14", "0.86"]'),
    ):
        description = (
            f"In the {period} of the NFL game between Steelers and Bengals, scheduled for "
            "November 15 at 8:20 PM ET:\n\n"
            f'This market will resolve to "Steelers" if the Steelers outscore the Bengals '
            f"in the {period}.\n\n"
            f'This market will resolve to "Bengals" if the Bengals outscore the Steelers '
            f"in the {period}.\n\n"
            f"If both teams score the same number of points in the {period}, this market "
            "will resolve 50-50.\n\n"
            "Only points scored during that period count; overtime is not included.\n\n"
            "If the game is postponed, this market will remain open until the game has been "
            "completed. If the game is canceled entirely, with no make-up game, this market "
            "will resolve 50-50."
        )
        markets.append({
            **moneyline(), "id": identifier, "sportsMarketType": kind,
            "question": "Steelers vs. Bengals: " + heading, "groupItemTitle": heading,
            "description": description, "groupItemThreshold": "1", "outcomePrices": prices,
        })
    markets.extend([moneyline(), {
        **moneyline(), "id": "6305290", "question": "Spread: Steelers (-1.5)",
        "sportsMarketType": "spreads", "outcomePrices": '["0.01", "0.99"]',
    }])
    return {
        "id": "1258853", "title": "Steelers vs. Bengals", "description": GAME_DESCRIPTION,
        "slug": "nfl-pit-cin-2026-11-16", "volume24hr": 120.5,
        "active": True, "closed": False, "archived": False, "negRisk": False,
        "gameId": 19602, "eventDate": "2026-11-15", "startTime": "2026-11-16T01:20:00Z",
        "endDate": "2026-11-16T01:20:00Z", "seriesSlug": "nfl-2026",
        "sport": {"id": 10, "sport": "nfl", "name": "NFL", "series": "12185"},
        "markets": markets,
    }


def nominee(identifier: str, name: str, prices: tuple[str, str]) -> WireObject:
    return {
        "id": identifier,
        "question": f"Will {name} win the 2028 Republican presidential nomination?",
        "description": NOMINATION_DESCRIPTION, "groupItemTitle": name,
        "groupItemThreshold": "1", "startDate": "2025-07-11T19:42:02.156Z",
        "endDate": "2028-11-08T04:59:00Z", "active": True, "closed": False,
        "archived": False, "acceptingOrders": True, "negRisk": True,
        "negRiskMarketID": NOMINATION_GROUP, "outcomes": '["Yes", "No"]',
        "outcomePrices": json.dumps(prices),
    }


def nomination_parent(markets: list[JsonValue]) -> WireObject:
    return {
        "id": "31875", "title": "Republican Presidential Nominee 2028",
        "description": NOMINATION_DESCRIPTION, "slug": "republican-presidential-nominee-2028",
        "volume24hr": 90.5, "active": True, "closed": False, "archived": False,
        "negRisk": True, "negRiskMarketID": NOMINATION_GROUP,
        "electionType": "Republican Nomination", "startTime": "2028-11-07T12:00:00Z",
        "endDate": "2028-11-08T04:59:00Z", "markets": markets,
    }


def digest_text(batch: SourceBatch) -> str:
    assert len(batch.events) == 1
    content = batch.events[0].content
    assert isinstance(content, TextContent)
    return content.text
