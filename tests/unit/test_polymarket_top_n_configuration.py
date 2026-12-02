import pytest
from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import builtin_registry


@pytest.mark.parametrize(("options", "expected"), (
    ("", 10), ("    options: {top_n: 10}\n", 10),
    ("    options: {top_n: 20}\n", 20), ("    options: {top_n: 100}\n", 100),
))
def test_normalizes_top_n_when_omitted_or_inclusive_supported_integer(
    options: str, expected: int,
) -> None:
    # Given a source with omitted or explicitly supported Top N.
    text = "schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
    # When the public configuration loader normalizes its options.
    parsed = parse_configuration(text + options, builtin_registry())
    # Then the configured count is retained, with ten as the default.
    assert parsed.config.sources[0].options["top_n"] == expected


@pytest.mark.parametrize(("value", "error_type"), (
    (9, "greater_than_equal"), (101, "less_than_equal"),
    (True, "int_type"), (False, "int_type"), (20.0, "int_type"),
    ("20", "int_type"), (None, "int_type"),
))
def test_rejects_top_n_when_out_of_range_or_not_strict_integer(
    value: JsonValue, error_type: str,
) -> None:
    # Given values a coercing integer field might accept.
    # When the public options schema parses the boundary.
    with pytest.raises(ValidationError) as raised:
        PolymarketTop10Options.model_validate({"top_n": value})
    # Then the field enforces integer type and inclusive bounds.
    error = raised.value.errors(include_input=False)[0]
    assert (error["loc"], error["type"]) == (("top_n",), error_type)


@pytest.mark.parametrize("value", ("9", "101", "true", "false", "20.0", "'20'", "null"))
def test_rejects_top_n_safely_when_yaml_value_is_invalid(value: str) -> None:
    # Given invalid counts at the real YAML boundary.
    text = ("schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
            f"    options: {{top_n: {value}}}\n")
    # When configuration is parsed.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry())
    # Then the safe error identifies the field without raw validation diagnostics.
    assert (raised.value.path, raised.value.reason) == ("sources.0.options.top_n", "invalid value")
