import re
from typing import Final

from relay_engine.domain.polymarket_types import GameWinnerEvidence, SportsFamily
from relay_engine.domain.polymarket_wire import PolymarketMarket

_DATE: Final = r"[A-Za-z]+, [A-Za-z]+ \d{1,2}, \d{4}"
_BASKET_FAMILIES: Final[tuple[tuple[SportsFamily, str], ...]] = (("nba", "NBA"), ("cbb", "CBB"))


def _normalized(value: str) -> str:
    return " ".join(value.replace("\u201c", '"').replace("\u201d", '"').split())


def verified_game(market: PolymarketMarket) -> GameWinnerEvidence | None:
    if market.outcomes is None or len(market.outcomes) != 2 or market.description is None:
        return None
    first, second = market.outcomes
    if first == second:
        return None
    description = _normalized(market.description)
    nfl_intro = re.escape(
        f"In the upcoming NFL football game between {first} and {second}, scheduled for ",
    ) + r"[A-Za-z]+ \d{1,2} at \d{1,2}:\d{2}(?:AM|PM) ET: "
    nfl_rules = (
        f'This market will resolve to "{first}" if {first} win the game. '
        f'This market will resolve to "{second}" if {second} win the game. '
        "Overtime is included if played. "
        "If the game ends in a tie, this market will resolve 50-50. "
        "If the game is postponed, this market will remain open until the game has been completed. "
        "If the game is canceled entirely, with no make-up game, this market will resolve 50-50."
    )
    if re.fullmatch(nfl_intro + re.escape(nfl_rules), description) is not None:
        return GameWinnerEvidence("nfl", (first, second))
    for family, league in _BASKET_FAMILIES:
        introduction = re.escape(
            f"In the upcoming {league} game between {first} and {second}, "
            "originally scheduled for ",
        ) + _DATE + r" at \d{1,2}:\d{2} (?:AM|PM) ET "
        winner_rules = (
            "(as of creation of the first market related to the event): "
            f'If the {first} win, the market will resolve to "{first}". '
            f'If the {second} win, the market will resolve to "{second}". '
            "If this market's outcome was definitively determined under its rules by the listed "
            "resolution sources before abandonment, that outcome will stand. Otherwise, the "
            "following no-result provisions apply. If the game is canceled, does not start by "
        )
        ending = (
            ", 11:59 PM ET, or is abandoned with no official result by that time, this market "
            "will resolve 50-50. The result will be determined based on the final score including "
            "any overtime periods."
        )
        pattern = introduction + re.escape(winner_rules) + _DATE + re.escape(ending)
        if re.fullmatch(pattern, description) is not None:
            return GameWinnerEvidence(family, (first, second))
    return None


def verified_nominee_name(market: PolymarketMarket, parent_description: str | None) -> str | None:
    question = re.fullmatch(
        r"Will (.+) win the (\d{4}) Republican presidential nomination\?", market.question or "",
    )
    if question is None or market.description is None or parent_description is None:
        return None
    name, year = question.groups()
    if market.group_item_title != name:
        return None
    rules = (
        f'This market will resolve to "Yes" if the named individual wins and accepts the {year} '
        "nomination of the Republican Party for U.S. president. Otherwise, this market will "
        'resolve to "No". The resolution source for this market will be a consensus of official '
        "Republican Party sources. Any replacement of the Republican nominee before election day "
        "will not change the resolution of the market."
    )
    if _normalized(market.description) != rules or _normalized(parent_description) != rules:
        return None
    return name
