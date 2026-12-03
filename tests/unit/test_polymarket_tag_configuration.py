import json
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from relay_engine.application.config_check import check_configuration
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runtime_fixture import source_configuration
from tests.unit.config_fixture import MINIMAL
from tests.unit.test_config_credentials import NamesOnlyEnvironment


@pytest.mark.parametrize("options_line", ("", "    options: {}\n",
                                          "    options: {exclude_tag_ids: []}\n"))
def test_normalizes_empty_policy_when_options_are_omitted_or_empty(options_line: str) -> None:
    # Given a source using any supported empty spelling.
    text = "schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
    # When the real loader and plugin normalization parse it.
    parsed = parse_configuration(text + options_line, builtin_registry())
    # Then the effective options always include empty exclusions and disabled debug.
    assert parsed.config.sources[0].options == {
        "debug": False, "top_n": 10, "exclude_tag_ids": [],
        "event_budget_bytes": 500,
        "llm_summary": {
            "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
        },
    }


@pytest.mark.parametrize("identifiers", (["1", "21", "100639"],
                                         ["100639", "21", "1", "21", "1"]))
def test_normalizes_ids_when_canonical_inputs_are_reordered_or_duplicated(
    identifiers: list[str],
) -> None:
    # Given canonical IDs with set semantics.
    source = polymarket_config()
    source["options"] = {"exclude_tag_ids": [*identifiers]}
    # When configuration is parsed.
    parsed = source_configuration([source])
    # Then IDs have numeric order without duplicates.
    assert parsed.config.sources[0].options == {
        "debug": False, "top_n": 10, "exclude_tag_ids": ["1", "21", "100639"],
        "event_budget_bytes": 500,
        "llm_summary": {
            "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
        },
    }


def test_orders_huge_ids_when_canonical_strings_exceed_integer_conversion_limits() -> None:
    # Given IDs longer than the interpreter's normal decimal conversion limit.
    lower, upper = "1" + "0" * 5000, "9" * 5001
    source = polymarket_config() | {"options": {
        "exclude_tag_ids": [upper, "21", lower, "1", upper],
    }}
    # When the actual configuration boundary normalizes them.
    parsed = source_configuration([source])
    # Then arbitrary canonical lengths retain exact string values and numeric order.
    assert parsed.config.sources[0].options == {
        "debug": False, "top_n": 10, "exclude_tag_ids": ["1", "21", lower, upper],
        "event_budget_bytes": 500,
        "llm_summary": {
            "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
        },
    }


@pytest.mark.parametrize("value", (
    "null", "{}", "1", "true", "1.5", "'private-options-canary'",
    "[1]", "[21]", "[100639]", "[0x15]", "[025]", "[1:01]", "[1.0]", "[1.0e+2]",
    "[true]", "[false]", "[null]", "[[]]", "[{}]",
    *(json.dumps([identifier]) for identifier in (
        "", "0", "01", "+1", "-1", " 1", "1 ", "1\n", "1.0", "\u0661", "\uff11",
        "private-options-canary",
    )),
))
def test_rejects_policy_safely_when_yaml_outer_or_item_values_are_invalid(value: str) -> None:
    # Given invalid YAML values, including values resolved as numbers by UniqueSafeLoader.
    text = ("schema_version: 1\nsources:\n  - id: top10\n    plugin: polymarket_top10\n"
            f"    options: {{exclude_tag_ids: {value}}}\n")
    # When the configuration boundary parses them.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry())
    # Then errors identify the field without exposing input or validation diagnostics.
    assert raised.value.path.startswith("sources.0.options.exclude_tag_ids")
    assert raised.value.reason == "invalid value"
    assert "private-options-canary" not in str(raised.value)


@pytest.mark.parametrize("value", (("1",), frozenset({"1"})))
def test_rejects_nonlist_container_when_options_are_validated_directly(
    value: tuple[str, ...] | frozenset[str],
) -> None:
    # Given Python containers that a permissive list field would coerce.
    # When the public options schema validates them.
    with pytest.raises(ValidationError) as raised:
        PolymarketTop10Options.model_validate({"exclude_tag_ids": value})
    # Then strictness applies to the outer list as well as its items.
    assert raised.value.errors(include_input=False)[0]["type"] == "list_type"


def test_validates_items_before_normalizing_when_invalid_values_follow_duplicates() -> None:
    # Given duplicates before an invalid item with a meaningful original ordinal.
    options = {"exclude_tag_ids": ["21", "1", "21", True]}
    # When the options schema validates the complete list.
    with pytest.raises(ValidationError) as raised:
        PolymarketTop10Options.model_validate(options)
    # Then item validation uses the original list before any deduplication or sorting.
    assert raised.value.errors(include_input=False)[0]["loc"] == ("exclude_tag_ids", 3)
    assert raised.value.errors(include_input=False)[0]["type"] == "string_type"


def test_preserves_input_when_multiple_sources_share_the_same_options_object() -> None:
    # Given two source entries sharing one mutable input options list.
    shared: dict[str, JsonValue] = {"exclude_tag_ids": ["21", "1", "21"]}
    sources = [polymarket_config() | {"id": name, "options": shared}
               for name in ("first", "second")]
    before = deepcopy(sources)
    # When each source's options are independently validated.
    normalized = [PolymarketTop10Options.model_validate(source["options"]) for source in sources]
    # Then validation leaves the aliased caller input unchanged and produces isolated lists.
    assert sources == before
    assert sources[0]["options"] is sources[1]["options"]
    assert [item.exclude_tag_ids for item in normalized] == [["1", "21"], ["1", "21"]]
    normalized[0].exclude_tag_ids.append("100639")
    assert normalized[1].exclude_tag_ids == ["1", "21"]
    assert sources == before


def test_normalizes_each_source_when_real_yaml_options_use_an_anchor_and_alias() -> None:
    # Given an anchor on one existing fixture source and its alias on the other.
    text = """
schema_version: 1
sources:
  - id: first
    plugin: polymarket_top10
    options: &policy
      exclude_tag_ids: ['100639', '21', '1', '21']
  - id: second
    plugin: polymarket_top10
    options: *policy
"""
    # When parse_configuration uses its real UniqueSafeLoader path.
    parsed = parse_configuration(text, builtin_registry())
    # Then both entries are normalized independently without changing the other list.
    first, second = parsed.config.sources
    assert first.options == second.options == {
        "debug": False, "top_n": 10, "exclude_tag_ids": ["1", "21", "100639"],
        "event_budget_bytes": 500,
        "llm_summary": {
            "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
        },
    }
    identifiers = first.options["exclude_tag_ids"]
    assert isinstance(identifiers, list)
    identifiers.append("999")
    assert second.options == {
        "debug": False, "top_n": 10, "exclude_tag_ids": ["1", "21", "100639"],
        "event_budget_bytes": 500,
        "llm_summary": {
            "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
        },
    }


@pytest.mark.parametrize("index", (0, 1))
def test_rejects_invalid_policy_when_either_source_schema_validates_it(index: int) -> None:
    # Given invalid options on either fixture source, with the other kept valid.
    sources = [polymarket_config() | {"id": name} for name in ("first", "second")]
    sources[index]["options"] = {"exclude_tag_ids": ["01"]}
    # When source normalization visits each entry.
    with pytest.raises(ConfigurationError) as raised:
        source_configuration(sources)
    # Then the failing source retains its own error path.
    assert raised.value.path == f"sources.{index}.options.exclude_tag_ids.0"


@pytest.mark.parametrize("identifiers", ([], ["1", "21"], ["21", "1", "21"], ["100639"]))
def test_preserves_routing_snapshot_when_only_exclusion_policy_changes(
    identifiers: list[str],
) -> None:
    # Given unchanged routing and source identities with a changed acquisition policy.
    document: dict[str, JsonValue] = {
        "schema_version": 1, "sources": [polymarket_config()],
        "clients": [{"id": "notices", "plugin": "apprise"}],
        "targets": [{"id": "alerts", "client_id": "notices",
                     "destination": {"url_env": "TELEGRAM_APPRISE_URL"}}],
        "routes": [{"id": "route", "source_ids": ["top10"], "target_ids": ["alerts"],
                    "processors": [{"plugin": "text_prefix", "options": {"prefix": "Digest"}}]}],
    }
    baseline = parse_configuration(
        json.dumps(document), builtin_registry(), NamesOnlyEnvironment(),
    ).snapshot
    source = polymarket_config()
    source["options"] = {"exclude_tag_ids": [*identifiers]}
    document["sources"] = [source]
    # When effective options are normalized and projected into routing.
    changed = parse_configuration(
        json.dumps(document), builtin_registry(), NamesOnlyEnvironment(),
    ).snapshot
    # Then both persisted routing representations remain identical.
    assert changed.rules_json == baseline.rules_json
    assert changed.config_hash == baseline.config_hash


def test_rejects_unknown_options_when_valid_exclusions_are_also_present() -> None:
    # Given a valid policy plus an unrelated unsupported option.
    source = polymarket_config() | {"options": {"exclude_tag_ids": ["1"], "limit": 5}}
    # When parsing configuration.
    with pytest.raises(ConfigurationError) as raised:
        source_configuration([source])
    # Then enabling exclusions preserves StrictModel's unknown-option rejection.
    assert raised.value.path == "sources.0.options.limit"


def test_checks_names_only_when_enabled_options_are_checked_without_runtime_io() -> None:
    # Given real secret references and enabled exclusions alongside the existing HTTP fixture.
    text = MINIMAL.replace("      external_id_path: id", "      external_id_path: id\n"
                           "      headers: {Authorization: '${ENV:MARKET_API_AUTH}'}")
    text = text.replace("clients:", "  - id: top10\n    plugin: polymarket_top10\n"
                        "    options: {exclude_tag_ids: ['21', '1', '21']}\nclients:")
    boundaries = (
        "relay_engine.infrastructure.secrets.SecretResolver.get",
        "relay_engine.application.polymarket_factory.PolymarketTop10Factory.create",
        "relay_engine.application.source_factory.HttpJsonPollFactory.create",
        "httpx.AsyncClient", "sqlite3.connect", "aiosqlite.connect",
    )
    with TemporaryDirectory(prefix="tag-config-boundary-") as directory, ExitStack() as stack:
        root = Path(directory)
        text = text.replace("storage: {}", f"storage: {{sqlite_path: '{root}/unused/relay.db'}}")
        text = text.replace("engine: {}", f"engine: {{log_file: '{root}/unused/relay.jsonl'}}")
        path = root / "relay.yaml"
        path.write_text(text, encoding="utf-8")
        for target in boundaries:
            stack.enter_context(patch(target, side_effect=AssertionError(target)))
        # When the real in-process config check receives names without readable values.
        checked = check_configuration(path, environment=NamesOnlyEnvironment())
        # Then normalization succeeds without executing factories or opening runtime resources.
        assert checked.config.sources[1].options == {
            "debug": False, "top_n": 10, "exclude_tag_ids": ["1", "21"],
            "event_budget_bytes": 500,
            "llm_summary": {
                "enabled": False, "max_concurrency": 1, "node": None, "timeout_seconds": 8,
            },
        }
        assert not (root / "unused").exists()
