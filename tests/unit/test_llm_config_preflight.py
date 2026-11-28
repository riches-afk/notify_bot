import json
import os
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from unittest.mock import patch

import pytest

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure import llm_config, llm_schema
from relay_engine.infrastructure.secrets import SecretResolver
from tests.unit.llm_config_fixture import (
    KEY_NAME,
    MIXED_ROOT,
    NODE,
    MembershipEnvironment,
    llm_text,
)

PRIVATE: Final = "private-llm-preflight-canary"


@dataclass(frozen=True, slots=True)
class CapturingEnvironment(Mapping[str, str]):
    entries: Mapping[str, str]
    reads: dict[str, int] = field(default_factory=dict)

    def __getitem__(self, key: str) -> str:
        self.reads[key] = self.reads.get(key, 0) + 1
        assert self.reads[key] == 1, "a configured secret was captured more than once"
        return self.entries[key]

    def __contains__[KeyT](self, key: KeyT) -> bool:
        return key in self.entries

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("loader iterated unrelated environment names")

    def __len__(self) -> int:
        raise AssertionError("loader inspected environment length or truthiness")


@pytest.fixture(autouse=True)
def clear_custom_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "")


@pytest.mark.parametrize("configured", [False, True], ids=["null", "configured"])
def test_requires_membership_only_when_helper_receives_optional_llm(
    configured: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given poisoned environment access and a process override irrelevant to names-only checks.
    config = llm_schema.LlmConfig.model_validate({
        "default_node": "primary", "nodes": {"primary": NODE},
    })
    environment = MembershipEnvironment(frozenset({KEY_NAME}))
    resolver = SecretResolver(environment)
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", PRIVATE)

    # When checking the optional section without reading key contents or process headers.
    llm_config.require_llm_secret_references(config if configured else None, resolver)

    # Then the names-only helper succeeds without any poisoned operation.
    assert environment.observed == ({True} if configured else set())


@pytest.mark.parametrize("missing", [KEY_NAME, "OTHER_LLM_KEY"])
def test_reports_missing_name_safely_when_helper_cannot_find_configured_key(missing: str) -> None:
    # Given a valid node with a private dynamic name and a missing configured key.
    config = llm_schema.LlmConfig.model_validate({"default_node": PRIVATE, "nodes": {
        PRIVATE: NODE, "second": {**NODE, "api_key_env": "OTHER_LLM_KEY"},
    }})
    names = frozenset({KEY_NAME, "OTHER_LLM_KEY"} - {missing})
    resolver = SecretResolver(MembershipEnvironment(names))

    # When checking required environment membership.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.require_llm_secret_references(config, resolver)

    # Then the configured environment name is reported at a fixed safe location.
    assert raised.value.path == "llm"
    assert missing in raised.value.reason
    assert PRIVATE not in str(raised.value)


def test_loads_llm_only_when_same_mixed_root_has_invalid_operational_bindings(
    tmp_path: Path,
) -> None:
    # Given uninstalled plugins, missing pipeline/proxy secrets, invalid references and lease.
    path = tmp_path / "relay.yaml"
    path.write_text(MIXED_ROOT + llm_text(), encoding="utf-8")
    with (
        patch.dict(sys.modules, {"openai": None, "httpx2": None}),
        patch("relay_engine.infrastructure.config.parse_configuration",
              side_effect=AssertionError("full operational parser")),
        patch("relay_engine.infrastructure.dlq_config.read_dlq_configuration",
              side_effect=AssertionError("cold operational parser")),
        patch("importlib.metadata.entry_points", side_effect=AssertionError("plugin discovery")),
        patch("sqlite3.connect", side_effect=AssertionError("storage initialization")),
    ):
        # When the LLM-only loader validates and projects the same shared root schema.
        resolved = llm_config.load_llm_configuration(path, environment={KEY_NAME: "synthetic-key"})

    # Then only the configured LLM section and its captured credential are returned.
    assert resolved.config.nodes["primary"].model == NODE["model"]
    assert resolved.config.nodes["primary"].base_url == NODE["base_url"]
    assert resolved.api_keys == {KEY_NAME: "synthetic-key"}


@pytest.mark.parametrize("storage", ["", ":memory:", "file:private?mode=rwc"])
def test_skips_pipeline_storage_policy_when_root_schema_allows_path(
    tmp_path: Path, storage: str,
) -> None:
    # Given a schema-valid storage value that cold/pipeline operational loaders reject.
    path = tmp_path / "relay.yaml"
    path.write_text("schema_version: 1\nstorage: {sqlite_path: " + json.dumps(storage) + "}" +
                    llm_text(), encoding="utf-8")

    # When projecting only the LLM configuration.
    resolved = llm_config.load_llm_configuration(path, environment={KEY_NAME: "synthetic-key"})

    # Then unrelated storage settings do not prevent LLM key preflight.
    assert resolved.api_keys == {KEY_NAME: "synthetic-key"}


@pytest.mark.parametrize("root", [
    MIXED_ROOT.replace("schema_version: 1", "schema_version: 2"),
    MIXED_ROOT.replace("id: feed", "id: 'invalid source id'"),
    MIXED_ROOT.replace("workers: {delivery_lease_seconds: 1}", "workers: {backlog_soft_limit: 0}"),
    MIXED_ROOT + f"\n{PRIVATE}: {PRIVATE}\n",
])
def test_rejects_root_schema_errors_when_llm_section_itself_is_valid(
    tmp_path: Path, root: str,
) -> None:
    # Given valid LLM settings in a document with an unrelated root schema violation.
    path = tmp_path / "relay.yaml"
    path.write_text(root + llm_text(), encoding="utf-8")

    # When validating the whole root before any secret value access.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(
            path, environment=MembershipEnvironment(frozenset({KEY_NAME})),
        )

    # Then raw-root slicing cannot hide the error, and dynamic inputs stay private.
    assert raised.value.path == "config"
    assert PRIVATE not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_captures_distinct_keys_once_when_nodes_share_credentials(tmp_path: Path) -> None:
    # Given three nodes, two distinct credentials and unrelated poisoned environment values.
    path = tmp_path / "relay.yaml"
    path.write_text(json.dumps({"schema_version": 1, "llm": {
        "default_node": "shared", "nodes": {"primary": NODE, "shared": NODE,
            "other": {**NODE, "api_key_env": "OTHER_LLM_KEY"}},
    }}), encoding="utf-8")
    environment = CapturingEnvironment({KEY_NAME: "  first-key  ", "OTHER_LLM_KEY": "second-key",
                                       "UNRELATED_SECRET": "\r\nprivate",
                                       "OPENAI_CUSTOM_HEADERS": PRIVATE})

    # When resolving the configured LLM keys from the supplied mapping.
    resolved = llm_config.load_llm_configuration(path, environment=environment)

    # Then each distinct relevant key is captured exactly once, without trimming or extra reads.
    assert resolved.api_keys == {KEY_NAME: "  first-key  ", "OTHER_LLM_KEY": "second-key"}
    assert environment.reads == {KEY_NAME: 1, "OTHER_LLM_KEY": 1}


@pytest.mark.parametrize("explicit_empty", [False, True], ids=["process-default", "explicit-empty"])
def test_respects_environment_selection_when_ambient_key_is_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit_empty: bool,
) -> None:
    # Given an ambient key distinct from any supplied mapping and a valid shared file.
    path = tmp_path / "relay.yaml"
    path.write_text("schema_version: 1" + llm_text(), encoding="utf-8")
    monkeypatch.setenv(KEY_NAME, "ambient-key")

    # When choosing process defaults or an intentionally empty supplied mapping.
    if explicit_empty:
        with pytest.raises(ConfigurationError) as raised:
            llm_config.load_llm_configuration(path, environment={})
        # Then explicit emptiness fails preflight rather than falling back to the ambient key.
        assert raised.value.path == "llm"
        assert "ambient-key" not in str(raised.value)
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None
    else:
        resolved = llm_config.load_llm_configuration(path)
        # Then only the default None selection reads the process key.
        assert resolved.api_keys == {KEY_NAME: "ambient-key"}


@pytest.mark.parametrize("key", [
    "", " \t ", "private\rkey", "private\nkey", "private\tkey",
    "private\x00key", "private\x1fkey", "private\x7fkey", "privat\u00e9",
])
def test_rejects_key_safely_when_blank_non_ascii_or_header_unsafe(tmp_path: Path, key: str) -> None:
    # Given a present key that passes names-only checking but cannot safely become a header.
    path = tmp_path / "relay.yaml"
    path.write_text("schema_version: 1" + llm_text(), encoding="utf-8")

    # When the value preflight reads the relevant credential.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(path, environment={KEY_NAME: key})

    # Then a fixed safe configuration failure contains no raw key or node contents.
    assert raised.value.path == "llm"
    assert "private" not in str(raised.value)
    assert "privat\u00e9" not in str(raised.value)


@pytest.mark.parametrize("headers", ["Authorization: " + PRIVATE, " ", "\n"])
def test_rejects_process_headers_when_explicit_environment_has_only_valid_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headers: str,
) -> None:
    # Given SDK process headers that can override explicitly configured authentication.
    path = tmp_path / "relay.yaml"
    path.write_text("schema_version: 1" + llm_text(), encoding="utf-8")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", headers)

    # When preflighting a supplied mapping independently of the process environment.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(path, environment={KEY_NAME: "synthetic-key"})

    # Then the failure is safe and the caller's process environment is not mutated.
    assert raised.value.path == "llm"
    assert "OPENAI_CUSTOM_HEADERS" in raised.value.reason
    assert PRIVATE not in str(raised.value)
    assert os.environ["OPENAI_CUSTOM_HEADERS"] == headers


@pytest.mark.parametrize("section", ["", "\nllm: null"])
def test_requires_llm_section_when_loader_receives_absent_or_null_llm(
    tmp_path: Path, section: str,
) -> None:
    # Given a pipeline-valid document with no configured LLM section.
    path = tmp_path / "relay.yaml"
    path.write_text("schema_version: 1" + section, encoding="utf-8")

    # When loading the independently required LLM service configuration.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(path, environment={})

    # Then no implicit node or SDK default is substituted.
    assert raised.value.path == "llm"


@pytest.mark.parametrize("kind", ["missing", "directory", "non-utf8", "nul"])
def test_sanitizes_read_error_when_config_path_is_unreadable(tmp_path: Path, kind: str) -> None:
    # Given missing, directory, invalid-UTF-8 or NUL paths with private components.
    binary = tmp_path / (PRIVATE + ".yaml")
    binary.write_bytes(b"\xff")
    paths = {"missing": tmp_path / (PRIVATE + "-missing"), "directory": tmp_path,
             "non-utf8": binary, "nul": tmp_path / (PRIVATE + "\x00")}

    # When reading the LLM configuration through its public path boundary.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(paths[kind], environment={})

    # Then neither the path nor raw decoding/OS error details escape.
    assert raised.value.path == "config"
    assert PRIVATE not in str(raised.value)
    assert str(tmp_path) not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize("text", [
    "schema_version: 1\nschema_version: 1" + llm_text(),
    "schema_version: 1\nllm: [" + PRIVATE,
    f"schema_version: 1\nllm: !!python/object:{PRIVATE} {{}}",
    'schema_version: 1\nllm: {private: "\\uD800"}',
    "schema_version: 1" + llm_text({**NODE, "temperature": float("nan")}).replace("NaN", ".nan"),
])
def test_sanitizes_yaml_error_when_document_is_unsafe_or_non_json(
    tmp_path: Path, text: str,
) -> None:
    # Given malformed, duplicate-key, unsafe-tag, invalid-Unicode or nonfinite YAML inputs.
    path = tmp_path / "relay.yaml"
    path.write_text(text, encoding="utf-8")

    # When the LLM loader uses the existing safe YAML boundary.
    with pytest.raises(ConfigurationError) as raised:
        llm_config.load_llm_configuration(path, environment={})

    # Then safe YAML errors contain no input canary or raw parser source excerpts.
    assert raised.value.path == "yaml"
    assert PRIVATE not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
