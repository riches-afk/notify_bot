from dataclasses import replace
from unittest import TestCase

import pytest
from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import builtin_registry


@pytest.mark.parametrize(("options", "expected"), (
    ("", 500), ("    options: {event_budget_bytes: 1}\n", 1),
    ("    options: {event_budget_bytes: 777}\n", 777),
    ("    options: {event_budget_bytes: 1000000}\n", 1000000),
))
def test_normalizes_event_budget_when_omitted_or_positive_integer(
    options: str, expected: int,
) -> None:
    # Given omitted or explicitly positive per-event contributions.
    text = "schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
    # When the public loader normalizes the source options.
    parsed = parse_configuration(text + options, builtin_registry())
    # Then the default or custom contribution survives configuration parsing.
    assert parsed.config.sources[0].options["event_budget_bytes"] == expected


@pytest.mark.parametrize(("value", "error_type"), (
    (0, "greater_than"), (-1, "greater_than"), (True, "int_type"),
    (False, "int_type"), (500.0, "int_type"), ("500", "int_type"), (None, "int_type"),
))
def test_rejects_event_budget_when_not_strict_positive_integer(
    value: JsonValue, error_type: str,
) -> None:
    # Given values that must not be coerced into valid byte contributions.
    # When the public schema parses the field.
    with pytest.raises(ValidationError) as raised:
        PolymarketTop10Options.model_validate({"event_budget_bytes": value})
    # Then strict type and positivity errors identify the budget field.
    error = raised.value.errors(include_input=False)[0]
    assert (error["loc"], error["type"]) == (("event_budget_bytes",), error_type)


@pytest.mark.parametrize("value", ("0", "-1", "true", "false", "500.0", "'500'", "null"))
def test_rejects_event_budget_safely_when_yaml_value_is_invalid(value: str) -> None:
    # Given an invalid value at the real YAML boundary.
    text = ("schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
            f"    options: {{event_budget_bytes: {value}}}\n")
    # When the configuration loader validates the options.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry())
    # Then safe diagnostics identify the exact configuration field.
    assert (raised.value.path, raised.value.reason) == (
        "sources.0.options.event_budget_bytes", "invalid value",
    )


@pytest.mark.parametrize(("top_n", "contribution", "expected"), (
    (10, 500, 5000), (20, 500, 10000), (100, 500, 50000), (20, 777, 15540),
))
def test_derives_pool_when_settings_are_initialized_or_replaced(
    top_n: int, contribution: int, expected: int,
) -> None:
    # Given default settings and a source-specific contribution and count.
    defaults = PolymarketSettings()
    # When factory-style replacement initializes the source settings.
    settings = replace(defaults, top_n=top_n, event_budget_bytes=contribution)
    # Then the immutable pool uses the configured count and the default remains unchanged.
    assert settings.total_text_budget == expected
    assert (defaults.event_budget_bytes, defaults.total_text_budget) == (500, 5000)


class PolymarketBudgetSettingsTests(TestCase):
    def test_rejects_settings_when_event_budget_is_not_strict_positive_integer(self) -> None:
        # Given invalid direct settings inputs as well as configuration inputs.
        for value in (0, -1, True, False, 500.0, "500", None):
            with self.subTest(value=value):
                # When source settings are initialized; Then invalid contributions are rejected.
                self.assertRaises(
                    ValueConstraintError, PolymarketSettings, event_budget_bytes=value,
                )
