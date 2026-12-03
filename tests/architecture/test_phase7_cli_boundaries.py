from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

from tests.architecture.import_rules import check_imports, import_is_allowed, scan_tree

CLI_MODULES: Final = (
    "cli", "cli_arguments", "cli_operations", "cli_matrix", "cli_matrix_identity",
    "cli_ctrl", "cli_ctrl_child",
)


def project_imports(dependency: str, relative: str = ".") -> tuple[str, ...]:
    return (
        f"import relay_engine.{dependency} as peer",
        f"from relay_engine.{dependency} import value as peer",
        f"from relay_engine import {dependency} as peer",
        f"from {relative}{dependency} import value as peer",
        f"from {relative} import {dependency} as peer",
    )


class PhaseSevenCliBoundaries(TestCase):
    def test_rejects_import_when_cli_helpers_access_implementation_layers(self) -> None:
        """Given CLI helpers; When importing implementations; Then enforce the CLI boundary."""
        for module in CLI_MODULES:
            for dependency in ("sources", "clients", "infrastructure", "processing", "contracts"):
                for statement in project_imports(dependency):
                    with self.subTest(module=module, statement=statement):
                        violations = check_imports(statement, f"relay_engine.{module}")

                        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_cli_helpers_access_drivers_or_third_party_libraries(self) -> None:
        """Given CLI helpers; When bypassing application with I/O or Pydantic; Then reject it."""
        for module in CLI_MODULES:
            for dependency in (
                "socket", "ssl", "http.client", "urllib.request", "sqlite3", "aiosqlite",
                "httpx", "websockets", "apprise", "apscheduler", "pydantic", "yaml",
            ):
                for statement in (f"import {dependency} as api", f"from {dependency} import api"):
                    with self.subTest(module=module, statement=statement):
                        violations = check_imports(statement, f"relay_engine.{module}")

                        self.assertEqual(len(violations), 1)

    def test_rejects_loop_when_cli_helpers_embed_business_algorithms(self) -> None:
        """Given each CLI module; When a function owns a business loop; Then reject the loop."""
        loops = (
            "def run(items):\n    for item in items:\n        item.validate()",
            "def run(items):\n    while items:\n        items.pop().validate()",
            "async def run(items):\n    async for item in items:\n        item.validate()",
        )
        for module in CLI_MODULES:
            for source in loops:
                with self.subTest(module=module, source=source):
                    violations = check_imports(source, f"relay_engine.{module}")

                    self.assertEqual(violations, (
                        f"relay_engine.{module}:2: loop in composition module",
                    ))

    def test_accepts_import_when_cli_modules_only_compose_permitted_layers(self) -> None:
        """Given exact CLI modules; When composing application/domain/peers; Then accept them."""
        for module in CLI_MODULES:
            for dependency in ("application", "bootstrap", "domain", *CLI_MODULES):
                for statement in project_imports(dependency):
                    with self.subTest(module=module, statement=statement):
                        violations = check_imports(statement, f"relay_engine.{module}")

                        self.assertEqual(violations, ())

    def test_accepts_import_when_cli_helpers_use_only_standard_library_utilities(self) -> None:
        """Given CLI helpers; When using stdlib parsing/startup/JSON APIs; Then accept them."""
        source = ("import argparse, asyncio, json\nfrom pathlib import Path\n"
                  "from typing import TYPE_CHECKING, assert_never")
        for module in CLI_MODULES:
            with self.subTest(module=module):
                violations = check_imports(source, f"relay_engine.{module}")

                self.assertEqual(violations, ())

    def test_rejects_import_when_non_cli_layers_reference_cli_helpers(self) -> None:
        """Given other project layers; When importing CLI helpers by any spelling; Then reject."""
        for layer in (
            "domain", "contracts", "sources", "processing", "clients", "infrastructure",
            "application", "bootstrap",
        ):
            module = "bootstrap" if layer == "bootstrap" else f"{layer}.example"
            relative = "." if layer == "bootstrap" else ".."
            for dependency in CLI_MODULES:
                for statement in project_imports(dependency, relative):
                    with self.subTest(module=module, statement=statement):
                        source = f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"

                        violations = check_imports(source, f"relay_engine.{module}")

                        self.assertEqual(len(violations), 1)
                        self.assertIn(":3: forbidden import ", violations[0])

    def test_checks_every_alias_when_cli_helper_imports_are_nested_or_type_only(self) -> None:
        """Given nested aliases; When checking type-only imports; Then reject each bad edge."""
        statements = (
            "import relay_engine.application, relay_engine.sources as source, "
            "relay_engine.clients as client",
            "from relay_engine import application, sources as source, clients as client",
            "from . import domain, infrastructure as store, clients as client",
        )
        for module in CLI_MODULES:
            for statement in statements:
                with self.subTest(module=module, statement=statement):
                    source = f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"

                    violations = check_imports(source, f"relay_engine.{module}")

                    self.assertEqual(len(violations), 2)
                    self.assertTrue(all(":3: forbidden import " in item for item in violations))

    def test_accepts_aliases_when_nested_cli_imports_stay_in_the_same_layer(self) -> None:
        """Given peer helpers; When nested aliases import exact CLI names; Then allow every edge."""
        source = ("def inspect():\n    if TYPE_CHECKING:\n"
                  "        from . import cli, cli_arguments as args, cli_operations as ops\n"
                  "        import relay_engine.cli_arguments, relay_engine.cli_operations")
        for module in CLI_MODULES:
            with self.subTest(module=module):
                violations = check_imports(source, f"relay_engine.{module}")

                self.assertEqual(violations, ())

    def test_rejects_import_when_root_modules_are_not_exact_cli_peers(self) -> None:
        """Given unknown CLI-like/root names; When imported by CLI; Then grant no blanket access."""
        statements = (
            *project_imports("cli_unknown"), *project_imports("utility"),
            *project_imports("cli_ctrl_unknown"), *project_imports("cli_ctrl_child_unknown"),
            "import relay_engine", "from relay_engine import *", "from . import *",
        )
        for module in CLI_MODULES:
            for source in statements:
                with self.subTest(module=module, source=source):
                    violations = check_imports(source, f"relay_engine.{module}")

                    self.assertEqual(len(violations), 1)

    def test_rejects_pydantic_when_composition_layers_would_bypass_stdlib_only_policy(self) -> None:
        """Given composition layers; When resolving Pydantic; Then keep it forbidden."""
        for layer in ("cli", "bootstrap", "application"):
            for dependency in ("pydantic", "pydantic.TypeAdapter"):
                with self.subTest(layer=layer, dependency=dependency):
                    allowed = import_is_allowed(layer, dependency)

                    self.assertFalse(allowed)

    def test_scans_helpers_when_root_cli_files_contain_forbidden_imports(self) -> None:
        """Given real helper filenames in a temporary tree; When scanning; Then check each file."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "relay_engine"
            package.mkdir()
            for module in CLI_MODULES:
                (package / f"{module}.py").write_text("import sqlite3", encoding="utf-8")

            violations = scan_tree(root)

        self.assertEqual(set(violations), {
            f"relay_engine.{module}:1: forbidden import sqlite3" for module in CLI_MODULES
        })

    def test_rejects_identity_infrastructure_when_scanning_cli_helper(self) -> None:
        """Given an identity helper; When scanning an infrastructure import; Then reject it."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "relay_engine"
            package.mkdir()
            (package / "cli_matrix_identity.py").write_text(
                "from relay_engine.infrastructure.matrix_identity_console "
                "import MatrixIdentityConsole", encoding="utf-8",
            )

            violations = scan_tree(root)

        self.assertEqual(violations, (
            "relay_engine.cli_matrix_identity:1: forbidden import "
            "relay_engine.infrastructure.matrix_identity_console.MatrixIdentityConsole",
        ))

    def test_rejects_source_client_edge_when_injected_into_a_repository_snapshot(self) -> None:
        """Given a copied source tree; When injecting Source-to-Client; Then the full scan fails."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        with TemporaryDirectory() as directory:
            root = Path(directory) / "src"
            copytree(source_root, root)
            (root / "relay_engine" / "sources" / "phase7_boundary_probe.py").write_text(
                "from relay_engine.clients import adapter", encoding="utf-8",
            )

            violations = scan_tree(root)

        self.assertIn(
            "relay_engine.sources.phase7_boundary_probe:1: forbidden import "
            "relay_engine.clients.adapter", violations,
        )
