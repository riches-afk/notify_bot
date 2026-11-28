import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.yaml_loader import load_yaml
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.llm_config_fixture import (
    KEY_NAME,
    MIXED_ROOT,
    NODE,
    MembershipEnvironment,
    llm_text,
)
from tests.unit.matrix_config_fixture import EXAMPLE_CONFIG_HASH, EXAMPLE_RULES_JSON
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON

ROOT: Final = Path(__file__).resolve().parents[2]
PRIVATE: Final = "private-llm-dynamic-canary"


@pytest.mark.parametrize("section", ["", "\nllm: null"])
@pytest.mark.filterwarnings("error::UserWarning")
def test_preserves_legacy_serialization_when_llm_is_absent_or_null(section: str) -> None:
    # Given a legacy root and its independently parsed serialization baseline.
    legacy = RelayConfig.model_validate({"schema_version": 1})

    # When the optional section is absent or explicitly null.
    config = RelayConfig.model_validate(load_yaml("schema_version: 1" + section))

    # Then neither Python nor JSON serialization gains an llm field.
    assert "llm" not in config.model_dump()
    assert "llm" not in json.loads(config.model_dump_json())
    assert config.model_dump() == legacy.model_dump()
    assert config.model_dump_json() == legacy.model_dump_json()


@pytest.mark.parametrize("section", ["", "\nllm: null", llm_text()])
@pytest.mark.filterwarnings("error::UserWarning")
def test_preserves_python_collections_when_root_serialization_wraps_llm(section: str) -> None:
    # Given nested pipeline tuples and an optional LLM section on the shared root.
    config = RelayConfig.model_validate(load_yaml(MINIMAL + section))

    # When serializing the whole root in its public Python and JSON modes.
    python_values = config.model_dump()
    json_values = json.loads(config.model_dump_json())

    # Then Python collections retain their legacy types while JSON has arrays.
    assert isinstance(python_values["routes"], tuple)
    assert isinstance(python_values["routes"][0]["processors"], tuple)
    assert python_values["routes"][0]["source_ids"] == ("feed",)
    assert json_values["routes"][0]["source_ids"] == ["feed"]


def test_checks_names_only_when_full_configuration_has_llm_nodes() -> None:
    # Given an environment that supports only name membership, including the pipeline name.
    environment = MembershipEnvironment(frozenset((*ENVIRONMENT, KEY_NAME)))

    # When the existing full parser validates the unified file.
    parsed = parse_configuration(MINIMAL + llm_text(), builtin_registry(), environment)

    # Then LLM configuration survives without reading any value or initializing an SDK.
    assert parsed.config.llm is not None
    assert parsed.config.llm.nodes["primary"].api_key_env == KEY_NAME
    assert parsed.snapshot.config_hash == PHASE2_CONFIG_HASH


@pytest.mark.parametrize("section", ["", "\nllm: null", llm_text(), llm_text({
    **NODE, "model": "other-model", "api_key_env": "ROTATED_LLM_KEY",
    "base_url": "https://other.example.org/another/v1", "temperature": 0,
})], ids=["removed", "null", "added", "changed"])
@pytest.mark.parametrize("example", [False, True], ids=["historical-minimal", "historical-example"])
def test_preserves_exact_snapshot_when_only_llm_configuration_changes(
    section: str, example: bool,
) -> None:
    # Given the unchanged, captured historical bytes and hashes, not regenerated expectations.
    text = (ROOT / "configs/relay.example.yaml").read_text() if example else MINIMAL
    rules = EXAMPLE_RULES_JSON if example else PHASE2_RULES_JSON
    config_hash = EXAMPLE_CONFIG_HASH if example else PHASE2_CONFIG_HASH
    environment = MembershipEnvironment(frozenset((*ENVIRONMENT, KEY_NAME, "ROTATED_LLM_KEY")))

    # When adding, changing or removing only the LLM section.
    parsed = parse_configuration(text + section, builtin_registry(), environment)

    # Then exact historical UTF-8 bytes and the independently captured hash are unchanged.
    assert parsed.snapshot.rules_json.encode("utf-8") == rules.encode("utf-8")
    assert parsed.snapshot.config_hash == config_hash


@pytest.mark.parametrize("location", ["node", "field", "list"])
def test_uses_fixed_path_when_raw_llm_env_traversal_has_dynamic_keys(location: str) -> None:
    # Given interpolation underneath attacker-controlled node names or unknown field names.
    sections = {
        "node": f"\nllm: {{nodes: {{{PRIVATE}: {{model: '${{ENV:PRIVATE_VALUE}}'}}}}}}",
        "field": f"\nllm: {{{PRIVATE}: '${{ENV:PRIVATE_VALUE}}'}}",
        "list": f"\nllm: {{{PRIVATE}: [{{{PRIVATE}: '${{ENV:PRIVATE_VALUE}}'}}]}}",
    }

    # When the pre-schema ENV traversal rejects the input.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(MINIMAL + sections[location], builtin_registry(), ENVIRONMENT)

    # Then the fixed public path and reason expose neither dynamic keys nor values.
    assert raised.value.path == "llm"
    assert raised.value.reason == "ENV references are not allowed here"
    assert PRIVATE not in str(raised.value)
    assert "PRIVATE_VALUE" not in str(raised.value)


@pytest.mark.parametrize("section", [
    f"\nllm: {{{PRIVATE}: {PRIVATE}}}",
    f"\nllm: {{default_node: primary, nodes: {{{PRIVATE}: {{model: {PRIVATE}}}}}}}",
    llm_text({**NODE, PRIVATE: PRIVATE}),
])
def test_uses_fixed_path_when_llm_schema_errors_have_dynamic_keys(section: str) -> None:
    # Given unknown LLM fields or invalid dynamic node names containing a private marker.
    text = MINIMAL + section

    # When the full parser converts a schema validation error.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), ENVIRONMENT)

    # Then its static LLM location replaces Pydantic's dynamic error location.
    assert raised.value.path == "config.llm"
    assert raised.value.reason == "invalid value"
    assert PRIVATE not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize("present", [False, True], ids=["missing", "present-empty"])
def test_config_check_distinguishes_missing_key_when_value_is_empty(
    tmp_path: Path, present: bool,
) -> None:
    # Given the actual CLI, no importable LLM SDK, and no ambient custom-header dependency.
    path = tmp_path / "relay.yaml"
    path.write_text(MINIMAL + llm_text(), encoding="utf-8")
    environment = {
        **ENVIRONMENT, "PYTHONPATH": str(ROOT / "src"),
        "TMPDIR": os.environ["TMPDIR"], "PYTHONDONTWRITEBYTECODE": "1",
        "OPENAI_CUSTOM_HEADERS": PRIVATE,
    }
    if present:
        environment[KEY_NAME] = ""
    program = (
        "import runpy, sys; sys.modules.update(openai=None, httpx2=None); "
        "runpy.run_module('relay_engine', run_name='__main__')"
    )

    # When checking the same unified configuration with a missing or present-empty key.
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, "config", "check", "-c", str(path)],
        cwd=ROOT, env=environment, capture_output=True, text=True, check=False, timeout=10,
    )

    # Then membership alone determines success, and config check creates no runtime state.
    assert result.returncode == (0 if present else 1), result.stderr
    if present:
        assert result.stdout.strip() == f"configuration valid: sha256={PHASE2_CONFIG_HASH}"
        assert result.stderr == ""
    else:
        assert result.stdout == ""
        assert KEY_NAME in result.stderr
        assert "llm" in result.stderr
    assert "Traceback" not in result.stderr
    assert PRIVATE not in result.stdout + result.stderr
    assert tuple(tmp_path.iterdir()) == (path,)


def test_cold_reads_without_secrets_or_sdk_when_mixed_root_has_llm(tmp_path: Path) -> None:
    # Given a fresh process, invalid operational bindings, and no usable environment secrets.
    path = tmp_path / "relay.yaml"
    path.write_text(MIXED_ROOT + llm_text(), encoding="utf-8")
    program = """
import sys
sys.modules.update(openai=None, httpx2=None)
from unittest.mock import patch
from pathlib import Path
from relay_engine.infrastructure.dlq_config import read_dlq_configuration
with patch('os.environ', {}), \
     patch('importlib.metadata.entry_points', side_effect=AssertionError('plugin discovery')), \
     patch('relay_engine.infrastructure.secrets.SecretResolver.require',
           side_effect=AssertionError('secret preflight')), \
     patch('relay_engine.infrastructure.secrets.SecretResolver.get',
           side_effect=AssertionError('secret read')), \
     patch('sqlite3.connect', side_effect=AssertionError('storage open')):
    config = read_dlq_configuration(Path(sys.argv[1]))
    print(config.llm.nodes['primary'].api_key_env)
"""

    # When the real cold loader validates the full shared schema.
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, str(path)], cwd=ROOT,
        env={"PYTHONPATH": str(ROOT / "src"), "TMPDIR": os.environ["TMPDIR"],
             "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=False, timeout=10,
    )

    # Then only base configuration is read, without plugins, credentials or database creation.
    assert result.returncode == 0, result.stderr
    assert result.stdout == KEY_NAME + "\n"
    assert result.stderr == ""
    assert tuple(tmp_path.iterdir()) == (path,)
