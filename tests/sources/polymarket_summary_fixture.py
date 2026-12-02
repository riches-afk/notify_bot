"""Synthetic, topic-neutral market records for generic summary contracts."""

import json

from relay_engine.domain.models import Content, JsonValue, SourceBatch, TextContent

type WireObject = dict[str, JsonValue]


def quoted_market(
    identifier: str = "signal", question: str = "Will the signal arrive?",
    prices: tuple[str, str] = ("0.255", "0.745"),
) -> WireObject:
    return {
        "id": identifier, "question": question,
        "active": True, "closed": False, "archived": False, "acceptingOrders": True,
        "outcomes": ["Yes", "No"], "outcomePrices": json.dumps(prices),
    }


def binary_parent() -> WireObject:
    return {
        "id": "binary", "title": "Signal arrival", "slug": "signal-arrival",
        "volume24hr": 120.5, "active": True, "closed": False, "archived": False,
        "markets": [quoted_market()],
    }


def option_market(identifier: str, label: str, prices: tuple[str, str]) -> WireObject:
    return {
        **quoted_market(identifier, f"Will the selected color be {label}?", prices),
        "groupItemTitle": label, "negRisk": True, "negRiskMarketID": "synthetic-choice",
        "description": "The selected color is determined by the published result.",
    }


def categorical_parent(markets: list[JsonValue]) -> WireObject:
    return {
        "id": "categorical", "title": "Selected color", "slug": "selected-color",
        "volume24hr": 90.5, "active": True, "closed": False, "archived": False,
        "negRisk": True, "negRiskMarketID": "synthetic-choice", "markets": markets,
    }


def unknown_parent() -> WireObject:
    return {
        **binary_parent(), "markets": [
            quoted_market(),
            {**quoted_market("closed", "Will the bell ring?"), "closed": True},
            {**quoted_market("paused", "Will the light flash?"), "acceptingOrders": False},
            {**quoted_market("unquoted", "Will the gate open?"), "outcomePrices": None},
        ],
    }


def digest_text(batch: SourceBatch) -> str:
    assert len(batch.events) == 1
    content = batch.events[0].content
    assert isinstance(content, TextContent)
    return content.text


def assert_rich_content(content: Content, expected_text: str) -> TextContent:
    assert isinstance(content, TextContent)
    assert content.text == expected_text
    assert content.presentation is not None
    assert content.presentation.render_text() == expected_text
    return content
