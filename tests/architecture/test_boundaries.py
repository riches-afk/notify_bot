from pathlib import Path
from unittest import TestCase

from tests.architecture.import_rules import check_imports


class ImportBoundaryTests(TestCase):
    def test_rejects_import_when_adapters_cross_layers(self) -> None:
        """Given adapter layers; When importing a peer; Then reject the import."""
        layers = ("sources", "processing", "clients")

        for importer in layers:
            for dependency in layers:
                if importer == dependency:
                    continue
                for statement in (
                    f"import relay_engine.{dependency}.adapter as adapter",
                    f"from relay_engine.{dependency} import adapter",
                    f"from relay_engine import {dependency}",
                    f"from ..{dependency} import adapter",
                    f"from .. import {dependency}",
                ):
                    with self.subTest(importer=importer, statement=statement):
                        violations = check_imports(
                            statement, f"relay_engine.{importer}.example"
                        )

                        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_public_layers_depend_on_implementations(self) -> None:
        """Given public layers; When importing implementations; Then reject them."""
        implementations = (
            "sources",
            "processing",
            "clients",
            "application",
            "infrastructure",
            "bootstrap",
            "cli",
            "storage",
        )

        for importer in ("domain", "contracts"):
            for dependency in implementations:
                for statement in (
                    f"import relay_engine.{dependency}",
                    f"from relay_engine.{dependency} import implementation",
                    f"from relay_engine import {dependency}",
                    f"from .. import {dependency}",
                ):
                    with self.subTest(importer=importer, statement=statement):
                        violations = check_imports(
                            statement, f"relay_engine.{importer}.example"
                        )

                        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_adapters_depend_on_orchestration(self) -> None:
        """Given adapters; When importing orchestration or storage; Then reject it."""
        for importer in ("sources", "processing", "clients"):
            for dependency in (
                "application", "infrastructure", "storage", "bootstrap", "cli"
            ):
                with self.subTest(importer=importer, dependency=dependency):
                    source = f"from relay_engine import {dependency}"

                    violations = check_imports(source, f"relay_engine.{importer}.adapter")

                    self.assertEqual(len(violations), 1)

    def test_rejects_import_when_processing_performs_external_io(self) -> None:
        """Given processing; When importing network, DB or scheduler APIs; Then reject."""
        dependencies = (
            "httpx",
            "requests",
            "aiohttp",
            "websockets",
            "socket",
            "http.client",
            "urllib.request",
            "sqlite3",
            "aiosqlite",
            "sqlalchemy",
            "apscheduler",
            "apprise",
        )

        for dependency in dependencies:
            for statement in (f"import {dependency}", f"from {dependency} import api"):
                with self.subTest(statement=statement):
                    violations = check_imports(statement, "relay_engine.processing.rules")

                    self.assertEqual(len(violations), 1)

    def test_rejects_import_when_sources_or_clients_access_db_or_scheduler(self) -> None:
        """Given an adapter; When importing DB or scheduling APIs; Then reject them."""
        for importer in ("sources", "clients"):
            for dependency in ("sqlite3", "aiosqlite", "apscheduler"):
                for statement in (f"import {dependency}", f"from {dependency} import api"):
                    with self.subTest(importer=importer, statement=statement):
                        violations = check_imports(
                            statement, f"relay_engine.{importer}.adapter"
                        )

                        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_domain_depends_on_contracts(self) -> None:
        """Given domain; When importing a public contract; Then reject the reverse edge."""
        source = "from relay_engine.contracts import source"

        violations = check_imports(source, "relay_engine.domain.models")

        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_public_layers_use_external_implementations(self) -> None:
        """Given public layers; When importing an SDK or I/O library; Then reject it."""
        for importer in ("domain", "contracts"):
            for dependency in ("httpx", "apprise", "sqlite3", "apscheduler"):
                with self.subTest(importer=importer, dependency=dependency):
                    source = f"import {dependency}"

                    violations = check_imports(source, f"relay_engine.{importer}.models")

                    self.assertEqual(len(violations), 1)

    def test_accepts_import_when_dependency_follows_layer_direction(self) -> None:
        """Given permitted dependencies; When checking imports; Then report no violations."""
        examples = (
            ("domain.models", "from pydantic import BaseModel\nfrom datetime import datetime"),
            ("contracts.source", "from relay_engine.domain import models"),
            ("sources.http", "import httpx\nfrom ..contracts import source"),
            ("sources.nested.adapter", "from ...domain import models"),
            ("processing.rules", "import re\nfrom ..contracts import processing"),
            ("clients.apprise_client", "import apprise\nfrom ..domain import models"),
            (
                "infrastructure.sqlite_store",
                "import aiosqlite\nfrom ..contracts import repository",
            ),
            ("application.runtime", "from ..sources import http_json_poll"),
            ("bootstrap", "from relay_engine.application import runtime"),
        )

        for module, source in examples:
            with self.subTest(module=module):
                violations = check_imports(source, f"relay_engine.{module}")

                self.assertEqual(violations, ())

    def test_checks_import_when_it_is_nested_or_type_only(self) -> None:
        """Given a type-only nested import; When checking its AST; Then still reject it."""
        source = "if TYPE_CHECKING:\n    from relay_engine.clients import adapter"

        violations = check_imports(source, "relay_engine.sources.example")

        self.assertEqual(len(violations), 1)
        self.assertIn(":2:", violations[0])

    def test_rejects_all_imports_when_statement_has_multiple_aliases(self) -> None:
        """Given multiple imports; When both cross layers; Then report both violations."""
        source = "import relay_engine.clients, relay_engine.processing"

        violations = check_imports(source, "relay_engine.sources.example")

        self.assertEqual(len(violations), 2)

    def test_checks_relative_import_when_module_is_package_initializer(self) -> None:
        """Given an initializer; When it imports a peer relatively; Then reject it."""
        source = "from ..clients import adapter"

        violations = check_imports(source, "relay_engine.sources.__init__")

        self.assertEqual(len(violations), 1)

    def test_rejects_import_when_root_or_wildcard_bypasses_named_layers(self) -> None:
        """Given restricted layers; When importing a root or forbidden wildcard; Then reject."""
        for source in (
            "import relay_engine",
            "from relay_engine import *",
            "from relay_engine.clients import *",
            "from ..clients import *",
        ):
            with self.subTest(source=source):
                violations = check_imports(source, "relay_engine.sources.adapter")

                self.assertEqual(len(violations), 1)

    def test_accepts_import_when_local_module_has_a_peer_layer_name(self) -> None:
        """Given a local module named clients; When importing it relatively; Then allow it."""
        source = "from . import clients"

        violations = check_imports(source, "relay_engine.sources.adapter")

        self.assertEqual(violations, ())

    def test_rejects_import_when_infrastructure_depends_on_adapter_implementations(self) -> None:
        """Given infrastructure; When importing another implementation layer; Then reject."""
        for dependency in ("sources", "processing", "clients", "application"):
            with self.subTest(dependency=dependency):
                source = f"from relay_engine import {dependency}"

                violations = check_imports(source, "relay_engine.infrastructure.store")

                self.assertEqual(len(violations), 1)


class PackageArchitectureTests(TestCase):
    def test_package_obeys_boundaries_when_all_source_files_are_checked(self) -> None:
        """Given the source tree; When checking every AST; Then no forbidden edges exist."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        package_root = source_root / "relay_engine"
        self.assertTrue(package_root.is_dir(), "src/relay_engine must exist")
        files = tuple(sorted(package_root.rglob("*.py")))
        self.assertTrue(files, "the architecture check must not pass on an empty tree")

        violations = tuple(
            violation
            for path in files
            for violation in check_imports(
                path.read_text(encoding="utf-8"),
                ".".join(path.relative_to(source_root).with_suffix("").parts),
            )
        )

        self.assertEqual(violations, (), "\n".join(violations))
