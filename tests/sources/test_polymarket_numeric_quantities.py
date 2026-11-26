from decimal import Decimal

import pytest

from relay_engine.domain.polymarket_numeric import parse_quantity


@pytest.mark.parametrize(("text", "value", "unit"), [
    ("100bps", "100", "bps"), ("100m", "100000000", None), ("100 ms", "100", "ms"),
    ("100k bps", "100000", "bps"), ("100 m", "100", "m"), ("100M", "100000000", None),
    ("-1,234.50k", "-1234500", None), ("+1,234,567.890b", "1234567890000000", None),
    (".125", "0.125", None), ("-.125K", "-125", None), ("0", "0", None),
    ("$100k", "100000", "$"), ("100k", "100000", None), ("\u20ac-1.25m", "-1250000", "\u20ac"),
    ("\u00a3100", "100", "\u00a3"), ("\u00a5100", "100", "\u00a5"),
    ("100%", "100", "%"), ("100 %", "100", "%"), ("100 bps", "100", "bps"),
    ("100basis points", "100", "basis points"), ("100 basis points", "100", "basis points"),
    ("100BPS", "100", "BPS"), ("100 MS", "100", "MS"),
    ("100k basis points", "100000", "basis points"),
    ("123456789012345678901234567890.123456789k", "123456789012345678901234567890123.456789", None),
])
def test_parses_exact_decimal_and_marker_when_complete_quantity_obeys_attachment_rules(
    text: str, value: str, unit: str | None,
) -> None:
    # Given valid complete quantity text, including reserved suffix precedence and long precision.
    # When the production quantity parser interprets the original tokens.
    quantity = parse_quantity(text)
    # Then exact Decimal arithmetic and literal marker identity survive without conversion.
    assert quantity is not None
    assert (quantity.value, quantity.unit) == (Decimal(value), unit)


@pytest.mark.parametrize("text", [
    "100ms", "100kbps", "100k%", "100mbps", "100kk", "100 k bps", "100k ms extra",
    "$100 bps", "$100%", "$100k USD", "\u20ac100 ms", "$$100", "100 USD bps", "100%%",
    "1,00", "12,34,567", "1234,567", "1,2345", "1,,000", ",100", "100,", "1 000",
    "100-200", "100 to 200", "100/200", "100 + 200", "~100", ">100", "100?", "100 extra text",
    "1e3", "NaN", "Infinity", "--100", "+-100", "100.2.3", "", "100$", "100kUSD",
])
def test_rejects_quantity_when_unconsumed_ambiguous_or_multiple_marker_text_remains(
    text: str,
) -> None:
    # Given unsupported full text that character stripping or greedy suffix splitting could accept.
    # When parsed at the numeric boundary.
    quantity = parse_quantity(text)
    # Then no manufactured number or currency-plus-unit quantity is returned.
    assert quantity is None
