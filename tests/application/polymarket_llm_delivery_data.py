import json
from hashlib import sha256
from typing import Final

from relay_engine.domain.models import JsonValue
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market

PARENT_TITLE: Final = "Who will win the 2027 French presidential election?"
CAMILLE_QUESTION: Final = "Will Camille Dupont win the 2027 French presidential election?"
ALEX_QUESTION: Final = "Will Alex Martin win the 2027 French presidential election?"
SIGNATURE: Final = sha256(b'["election"]').hexdigest()
CHECKPOINT: Final = {"version": 1, "revision": 1, "last_signature": SIGNATURE}
IDENTITY: Final = f"polymarket-top10:v1:1:{SIGNATURE}"
ORIGINAL_TEXT: Final = (
    "Polymarket Top 10 by 24h volume\n"
    "1. Who will win the 2027 French presidential election?\n"
    "24h volume: 120.50\n"
    "https://polymarket.com/event/election-winner\n"
    "Markets shown: 2/7\n"
    "Will Camille Dupont win the 2027 French presidential election? "
    "(market-implied probabilities):\n  Yes: 60.00%\n"
    "Will Alex Martin win the 2027 French presidential election? "
    "(market-implied probabilities):\n  Yes: 40.00%"
)
COMPACT_TEXT: Final = (
    "Polymarket Top 10 by 24h volume\n"
    "1. 2027 French presidential election winner\n"
    "24h volume: 120.50\n"
    "https://polymarket.com/event/election-winner\n"
    "Markets shown: 2/7\n"
    "Camille Dupont (market-implied probabilities):\n  Yes: 60.00%\n"
    "Alex Martin (market-implied probabilities):\n  Yes: 40.00%"
)
COMPACT_REPLY: Final = json.dumps({"version": 1, "parents": [{
    "ordinal": 1, "title": "2027 French presidential election winner", "children": [
        {"ordinal": 7, "label": "Camille Dupont"},
        {"ordinal": 2, "label": "Alex Martin"},
    ],
}]})


def election_page(identifier: str = "election") -> list[dict[str, JsonValue]]:
    markets: list[JsonValue] = [
        {**quoted_market(f"closed-{index}"), "closed": True} for index in range(7)
    ]
    markets[1] = {**quoted_market("alex", ALEX_QUESTION, ("0.4", "0.6")), "volume24hr": 100}
    markets[6] = {**quoted_market("camille", CAMILLE_QUESTION, ("0.6", "0.4")), "volume24hr": 200}
    return [{**binary_parent(), "id": identifier, "title": PARENT_TITLE,
             "slug": "election-winner", "markets": markets}]
