"""Synthetic wire data for direct generic parser contracts."""

from relay_engine.domain.models import JsonValue


def quoted_market(fields: dict[str, JsonValue] | None = None) -> dict[str, JsonValue]:
    return {
        "question": "Will the project launch by 2027-01-01 UTC?",
        "active": True, "closed": False, "archived": False, "acceptingOrders": True,
        "outcomes": ["Yes", "No"], "outcomePrices": ["0.63", "0.34"],
        **(fields or {}),
    }
