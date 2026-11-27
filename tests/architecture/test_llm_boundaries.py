import os
import subprocess
import sys
from pathlib import Path
from shutil import copytree
from typing import Final

import pytest

from tests.architecture.import_rules import check_imports, scan_tree
from tests.unit.config_fixture import MINIMAL
from tests.unit.llm_config_fixture import KEY_NAME, llm_text

ROOT: Final = Path(__file__).resolve().parents[2]
SDK_IMPORTS: Final = (
    ("import openai", ("openai",)),
    ("from openai import AsyncOpenAI", ("openai.AsyncOpenAI",)),
    ("import openai.types.chat as chat", ("openai.types.chat",)),
    ("from openai.types.chat import ChatCompletion", ("openai.types.chat.ChatCompletion",)),
    ("from openai.types.chat import *", ("openai.types.chat",)),
    ("import json, openai as sdk, openai.types as types", ("openai", "openai.types")),
    ("from openai import AsyncOpenAI as client, APIStatusError as failure",
     ("openai.AsyncOpenAI", "openai.APIStatusError")),
)


@pytest.mark.parametrize("module", [
    "sources.adapter", "clients.adapter", "processing.rules", "application.llm", "domain.llm",
    "contracts.llm", "bootstrap", "cli", "cli_arguments", "cli_operations", "cli_matrix",
])
def test_rejects_openai_when_importer_is_outside_infrastructure(module: str) -> None:
    # Given every non-driver layer and root, public-type, wildcard or mixed-alias SDK imports.
    for statement, dependencies in SDK_IMPORTS:
        for line, source in (
            (1, statement),
            (2, f"def inspect():\n    {statement}"),
            (2, f"if TYPE_CHECKING:\n    {statement}"),
            (3, f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"),
        ):
            # When the existing checker walks each top-level, nested or type-only AST.
            violations = check_imports(source, f"relay_engine.{module}")

            # Then every SDK edge is forbidden, even alongside an allowed stdlib import.
            assert violations == tuple(
                f"relay_engine.{module}:{line}: forbidden import {dependency}"
                for dependency in dependencies
            ), source


def test_accepts_openai_when_infrastructure_owns_the_sdk() -> None:
    # Given the driver owner and the same root/public-type import forms.
    for statement, _ in SDK_IMPORTS:
        for source in (statement, f"if TYPE_CHECKING:\n    {statement}"):
            # When checking infrastructure imports using the repository policy.
            violations = check_imports(source, "relay_engine.infrastructure.llm_service")

            # Then infrastructure can use the native SDK and its typed public models.
            assert violations == (), source


def test_accepts_repository_when_real_sources_are_scanned() -> None:
    # Given the actual source tree, including the application opener and native SDK owner.
    source_root = ROOT / "src"

    # When the real repository scanner checks every module.
    violations = scan_tree(source_root)

    # Then the current composition obeys all existing boundaries and the LLM driver boundary.
    assert violations == ()


def test_rejects_source_openai_when_injected_into_repository_copy(tmp_path: Path) -> None:
    # Given an unchanged repository copy with an injected nested type-only Source-to-SDK edge.
    root = tmp_path / "src"
    copytree(ROOT / "src", root)
    (root / "relay_engine/sources/llm_boundary_probe.py").write_text(
        "def inspect():\n    if TYPE_CHECKING:\n        from openai import AsyncOpenAI\n",
        encoding="utf-8",
    )

    # When scanning the entire copied tree through the existing checker.
    violations = scan_tree(root)

    # Then the injected source edge makes the repository scan fail with its exact location.
    assert violations == (
        "relay_engine.sources.llm_boundary_probe:3: forbidden import openai.AsyncOpenAI",
    )


@pytest.mark.parametrize("first_module", [
    "llm_schema", "config_schema", "llm_config", "config", "dlq_config",
])
def test_loads_shared_schema_when_fresh_imports_cannot_use_sdk_or_secret_preflight(
    tmp_path: Path, first_module: str,
) -> None:
    # Given a fresh interpreter, each possible first import and a shared file with LLM nodes.
    path = tmp_path / "relay.yaml"
    path.write_text(MINIMAL + llm_text(), encoding="utf-8")
    program = """
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

sys.modules.update(openai=None, httpx2=None)
with patch('os.environ', {}), \
     patch('relay_engine.infrastructure.secrets.SecretResolver.require',
           side_effect=AssertionError('secret preflight during import or schema validation')), \
     patch('relay_engine.infrastructure.secrets.SecretResolver.get',
           side_effect=AssertionError('secret read during import or schema validation')):
    import_module('relay_engine.infrastructure.' + sys.argv[2])
    from relay_engine.infrastructure.config import parse_configuration
    from relay_engine.infrastructure.config_schema import RelayConfig
    from relay_engine.infrastructure.dlq_config import read_dlq_configuration
    from relay_engine.infrastructure.llm_config import load_llm_configuration
    from relay_engine.infrastructure.llm_schema import LlmConfig
    from relay_engine.infrastructure.yaml_loader import load_yaml

    config = RelayConfig.model_validate(load_yaml(Path(sys.argv[1]).read_text(encoding='utf-8')))
    assert isinstance(config.llm, LlmConfig)
    assert sys.modules['openai'] is None and sys.modules['httpx2'] is None
    print(config.llm.nodes[config.llm.default_node].api_key_env)
"""

    # When importing the real schema/full/cold/LLM loaders and validating the shared root.
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, str(path), first_module], cwd=ROOT,
        env={"PYTHONPATH": str(ROOT / "src"), "TMPDIR": os.environ["TMPDIR"],
             "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=False, timeout=10,
    )

    # Then every import order is acyclic and root validation needs neither SDK nor credentials.
    assert result.returncode == 0, result.stderr
    assert result.stdout == KEY_NAME + "\n"
    assert result.stderr == ""
