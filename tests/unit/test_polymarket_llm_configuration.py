import json
from contextlib import ExitStack
from pathlib import Path
from typing import Final
from unittest.mock import patch

import pytest
from pydantic import JsonValue, ValidationError

from relay_engine.application.config_check import check_configuration
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import StrictModel
from relay_engine.infrastructure.dlq_config import read_dlq_configuration
from relay_engine.infrastructure.plugin_metadata import PluginLocation, PluginMetadata
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry, SchemaDescriptor, builtin_registry
from tests.unit.test_config_credentials import NamesOnlyEnvironment

INVALID_TIMEOUTS: Final[tuple[JsonValue, ...]] = (
    0, -1, True, False, "8", None, [], {}, float("nan"), float("inf"), -float("inf"),
)
INVALID_CONCURRENCY: Final[tuple[JsonValue, ...]] = (
    0, -1, True, False, "2", None, 1.0, 1.5, [], {},
    float("nan"), float("inf"), -float("inf"),
)


def source_document(summary: JsonValue, *, enabled: bool = True) -> dict[str, JsonValue]:
    return {"schema_version": 1, "sources": [{
        "id": "top10", "plugin": "polymarket_top10", "enabled": enabled,
        "options": {"llm_summary": summary},
    }]}


def configured_llm() -> dict[str, JsonValue]:
    node: dict[str, JsonValue] = {
        "base_url": "https://llm.example.org/v1", "api_key_env": "MARKET_API_AUTH",
        "model": "summary-model",
    }
    return {"default_node": "primary", "nodes": {"primary": node, "summary": node}}


@pytest.mark.parametrize("options", ({}, {"llm_summary": {}}))
def test_defaults_to_disabled_when_summary_options_are_absent_or_empty(
    options: dict[str, JsonValue],
) -> None:
    # Given legacy options or an explicitly empty nested object.
    # When the built-in options schema validates them.
    parsed = PolymarketTop10Options.model_validate(options)
    # Then the feature has a complete, disabled default configuration.
    assert parsed.model_dump(mode="json")["llm_summary"] == {
        "enabled": False, "node": None, "timeout_seconds": 8, "max_concurrency": 1,
    }
    assert type(parsed.llm_summary.model_dump()["max_concurrency"]) is int


@pytest.mark.parametrize(("timeout", "concurrency"), ((1, 1), (0.125, 3), (8.5, 20)))
@pytest.mark.parametrize("node", ("summary", "Summary_2-foo", "7"))
def test_retains_explicit_selection_when_enabled_options_are_valid(
    timeout: int | float, concurrency: int, node: str,
) -> None:
    # Given an explicit node, finite positive timeout and positive integer concurrency.
    summary = {
        "enabled": True, "node": node, "timeout_seconds": timeout,
        "max_concurrency": concurrency,
    }
    # When the public source options model validates them.
    parsed = PolymarketTop10Options.model_validate({"llm_summary": summary})
    # Then node selection, budget and integer concurrency survive normalization unchanged.
    assert parsed.model_dump(mode="json")["llm_summary"] == summary
    assert type(parsed.llm_summary.model_dump()["max_concurrency"]) is int


@pytest.mark.parametrize(("summary", "location"), (
    (None, ("llm_summary",)), ([], ("llm_summary",)),
    ({"enabled": "false"}, ("llm_summary", "enabled")),
    ({"enabled": 0}, ("llm_summary", "enabled")),
    ({"enabled": 1}, ("llm_summary", "enabled")),
    ({"enabled": None}, ("llm_summary", "enabled")),
    ({"enabled": True}, ("llm_summary",)),
    ({"enabled": True, "node": None}, ("llm_summary",)),
    *(({"node": value}, ("llm_summary", "node")) for value in (
        "", " ", " summary", "summary ", "summary\n", "a.b", "a/b", "摘要", 1, True,
    )),
    *(({"timeout_seconds": value}, ("llm_summary", "timeout_seconds"))
     for value in INVALID_TIMEOUTS),
    *(({"max_concurrency": value}, ("llm_summary", "max_concurrency"))
     for value in INVALID_CONCURRENCY),
    ({"unknown": "private-summary-canary"}, ("llm_summary", "unknown")),
))
def test_rejects_nested_options_when_values_violate_the_strict_contract(
    summary: JsonValue, location: tuple[str, ...],
) -> None:
    # Given invalid nested fields, independent of any optional root LLM dependency.
    # When the built-in options schema parses the supplied values.
    with pytest.raises(ValidationError) as raised:
        PolymarketTop10Options.model_validate({"llm_summary": summary})
    # Then validation identifies the actual failing nested field.
    assert raised.value.errors(include_input=False)[0]["loc"] == location


@pytest.mark.parametrize("field", ("timeout_seconds", "max_concurrency"))
def test_reports_safe_option_path_when_full_parsing_rejects_a_numeric_string(field: str) -> None:
    # Given a source whose numeric option would require coercion.
    text = json.dumps(source_document({
        "enabled": True, "node": "summary", field: "private-summary-canary",
    }))
    # When the real parser validates options before cross references.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry())
    # Then the configuration error retains a safe, precise field path.
    assert raised.value.path == f"sources.0.options.llm_summary.{field}"
    assert raised.value.reason == "invalid value"
    assert "private-summary-canary" not in str(raised.value)


@pytest.mark.parametrize(("source_enabled", "summary_enabled"), ((True, False), (False, True)))
def test_needs_no_root_llm_when_source_or_feature_is_disabled(
    source_enabled: bool, summary_enabled: bool,
) -> None:
    # Given a syntactically valid reference with either admission switch disabled.
    document = source_document({"enabled": summary_enabled, "node": "unconfigured"},
                               enabled=source_enabled)
    # When full configuration parsing has no root LLM object to consume.
    parsed = parse_configuration(json.dumps(document), builtin_registry())
    # Then disabled configuration preserves the selected reference without binding it.
    assert parsed.config.sources[0].options["llm_summary"] == {
        "enabled": summary_enabled, "node": "unconfigured", "timeout_seconds": 8,
        "max_concurrency": 1,
    }


class CustomOptions(StrictModel):
    llm_summary: dict[str, JsonValue]


def test_preserves_custom_schema_when_plugin_uses_the_builtin_name() -> None:
    # Given another factory's options contract under the usual plugin name.
    registry = Registry()
    registry.register_schema(SchemaDescriptor(
        PluginLocation("sources", "polymarket_top10"),
        PluginMetadata(1, "test", CustomOptions, SourcePluginCapabilities(frozenset({"text"}))),
    ))
    summary: dict[str, JsonValue] = {"enabled": True, "node": "custom.node"}
    # When the full parser normalizes that registered schema.
    parsed = parse_configuration(json.dumps(source_document(summary)), registry)
    # Then no built-in LLM node interpretation is imposed on the custom schema.
    assert parsed.config.sources[0].options == {"llm_summary": summary}


def test_ignores_summary_options_when_cold_loading_opaque_plugin_configuration(
    tmp_path: Path,
) -> None:
    # Given intentionally invalid plugin options that cold operations must not interpret.
    summary: dict[str, JsonValue] = {
        "enabled": True, "node": None, "timeout_seconds": "opaque", "max_concurrency": "opaque",
    }
    document = source_document(summary)
    path = tmp_path / "relay.yaml"
    path.write_text(json.dumps(document), encoding="utf-8")
    # When the cold configuration loader reads only the root/storage contract.
    with patch("relay_engine.infrastructure.secrets.SecretResolver.require",
               side_effect=AssertionError("cold secret lookup")):
        parsed = read_dlq_configuration(path)
    # Then the opaque source payload remains intact.
    assert parsed.sources[0].options == {"llm_summary": summary}


class TestPolymarketLlmRootConfiguration:
    @pytest.mark.parametrize("root", ({}, {"llm": None}, {"llm": configured_llm()}),
                             ids=("absent", "null", "unknown"))
    def test_rejects_reference_when_selected_node_is_unconfigured(
        self, root: dict[str, JsonValue],
    ) -> None:
        # Given an enabled source; the default node cannot replace an unknown explicit name.
        document = source_document({"enabled": True, "node": "missing"}) | root
        # When full parsing binds the selected name to the optional root LLM configuration.
        with pytest.raises(ConfigurationError) as raised:
            parse_configuration(json.dumps(document), builtin_registry(), NamesOnlyEnvironment())
        # Then absent, null and unknown bindings all report the source's exact node field.
        assert raised.value.path == "sources.0.options.llm_summary.node"

    def test_checks_names_only_when_explicit_node_exists(self, tmp_path: Path) -> None:
        # Given the promised standalone root contract and unreadable environment values.
        document = source_document({"enabled": True, "node": "summary", "max_concurrency": 3})
        document["llm"] = configured_llm()
        document["storage"] = {"sqlite_path": str(tmp_path / "unused" / "relay.db")}
        path = tmp_path / "relay.yaml"
        path.write_text(json.dumps(document), encoding="utf-8")
        with ExitStack() as stack:
            for target in ("relay_engine.infrastructure.secrets.SecretResolver.get",
                           "relay_engine.application.polymarket_factory.PolymarketTop10Factory.create",
                           "httpx.AsyncClient", "aiohttp.ClientSession", "sqlite3.connect",
                           "aiosqlite.connect"):
                stack.enter_context(patch(target, side_effect=AssertionError(target)))
            # When the public config-check surface validates names and source references.
            parsed = check_configuration(path, environment=NamesOnlyEnvironment())
        # Then the explicit node survives without factories, provider I/O or SQLite writes.
        assert parsed.config.sources[0].options["llm_summary"] == {
            "enabled": True, "node": "summary", "timeout_seconds": 8, "max_concurrency": 3,
        }
        assert not (tmp_path / "unused").exists()

    @pytest.mark.parametrize("changes", (
        {"node": "primary", "timeout_seconds": 0.5}, {"max_concurrency": 3},
    ))
    def test_preserves_snapshot_when_summary_settings_change(
        self, changes: dict[str, JsonValue],
    ) -> None:
        # Given the same routing identity with different enabled acquisition-only settings.
        document = source_document({"enabled": True, "node": "summary"})
        document["llm"] = configured_llm()
        baseline = parse_configuration(json.dumps(document), builtin_registry(),
                                       NamesOnlyEnvironment()).snapshot
        summary: dict[str, JsonValue] = {"enabled": True, "node": "summary", **changes}
        document["sources"] = source_document(summary)["sources"]
        # When node/budget or only source concurrency changes.
        changed = parse_configuration(json.dumps(document), builtin_registry(),
                                      NamesOnlyEnvironment()).snapshot
        # Then neither source options nor root LLM configuration affect persisted routing.
        assert changed == baseline

    def test_binds_node_when_builtin_options_use_a_different_plugin_name(self) -> None:
        # Given the built-in options contract registered under a custom name.
        registry = builtin_registry()
        registry.register_schema(SchemaDescriptor(
            PluginLocation("sources", "summary_source"),
            PluginMetadata(1, "test", PolymarketTop10Options,
                           SourcePluginCapabilities(frozenset({"text"}))),
        ))
        text = json.dumps(source_document({"enabled": True, "node": "missing"})).replace(
            '"polymarket_top10"', '"summary_source"',
        )
        # When full parsing recognizes the validated options type.
        with pytest.raises(ConfigurationError) as raised:
            parse_configuration(text, registry)
        # Then cross-reference validation follows the options contract, regardless of name.
        assert raised.value.path == "sources.0.options.llm_summary.node"
