from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.architecture.import_rules import check_imports, scan_tree


class MatrixBoundaries(TestCase):
    def test_rejects_import_when_matrix_or_storage_drivers_escape_infrastructure(self) -> None:
        """Given non-driver layers; When importing Matrix/storage APIs; Then reject each edge."""
        modules = (
            "domain.models", "contracts.matrix_session", "sources.adapter", "processing.rules",
            "clients.matrix_e2ee", "application.runtime", "bootstrap", "cli", "cli_arguments",
            "cli_operations", "cli_matrix", "cli_matrix_identity", "cli_ctrl", "cli_ctrl_child",
        )
        for module in modules:
            for dependency in ("nio", "nio.store", "vodozemac", "peewee"):
                for statement, imported in (
                    (f"import {dependency} as driver", dependency),
                    (f"from {dependency} import value as driver", f"{dependency}.value"),
                ):
                    for line, source in (
                        (1, statement),
                        (2, f"def inspect():\n    {statement}"),
                        (2, f"if TYPE_CHECKING:\n    {statement}"),
                    ):
                        with self.subTest(module=module, source=source):
                            violations = check_imports(source, f"relay_engine.{module}")

                            self.assertEqual(violations, (
                                f"relay_engine.{module}:{line}: forbidden import {imported}",
                            ))

    def test_rejects_import_when_adapters_reference_matrix_infrastructure(self) -> None:
        """Given adapters; When nested/root/relative imports reach Matrix drivers; Then reject."""
        for layer in ("clients", "sources", "processing"):
            for module, relative in (("adapter", ".."), ("nested.adapter", "..."),
                                     ("__init__", "..")):
                for dependency in ("matrix_store", "matrix_state", "matrix_transport_policy"):
                    for statement in (
                        f"import relay_engine.infrastructure.{dependency} as driver",
                        f"from relay_engine.infrastructure.{dependency} import value as driver",
                        f"from relay_engine.infrastructure import {dependency} as driver",
                        "from relay_engine import infrastructure as driver",
                        f"from {relative}infrastructure.{dependency} import value as driver",
                        f"from {relative}infrastructure import {dependency} as driver",
                        f"from {relative} import infrastructure as driver",
                        f"from {relative}infrastructure.{dependency} import *",
                    ):
                        with self.subTest(layer=layer, module=module, statement=statement):
                            source = f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"

                            violations = check_imports(source, f"relay_engine.{layer}.{module}")

                            self.assertEqual(len(violations), 1)
                            self.assertIn(":3: forbidden import relay_engine.infrastructure",
                                          violations[0])

    def test_rejects_each_alias_when_nested_driver_imports_mix_allowed_and_forbidden(self) -> None:
        """Given nested aliases; When importing drivers beside stdlib; Then reject every driver."""
        statements = (
            "import json, nio as matrix, vodozemac as crypto, peewee as store",
            "from nio import AsyncClient as client, AsyncClientConfig as config, "
            "SqliteStore as store",
        )
        for layer in ("clients", "sources", "processing"):
            for statement in statements:
                with self.subTest(layer=layer, statement=statement):
                    source = f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"

                    violations = check_imports(source, f"relay_engine.{layer}.adapter")

                    self.assertEqual(len(violations), 3)
                    self.assertTrue(all(":3: forbidden import " in item for item in violations))

    def test_accepts_import_when_infrastructure_owns_matrix_and_storage_drivers(self) -> None:
        """Given infrastructure; When importing Matrix/storage drivers; Then allow each API."""
        for dependency in ("nio", "nio.store", "vodozemac", "peewee", "sqlite3", "aiosqlite",
                           "sqlalchemy", "apscheduler"):
            for statement in (f"import {dependency} as driver",
                              f"from {dependency} import value as driver"):
                for source in (statement, f"if TYPE_CHECKING:\n    {statement}"):
                    with self.subTest(source=source):
                        violations = check_imports(
                            source, "relay_engine.infrastructure.matrix_store"
                        )

                        self.assertEqual(violations, ())

    def test_accepts_import_when_matrix_client_depends_on_session_contract(self) -> None:
        """Given the Matrix client; When importing its session port; Then permit the contract."""
        for statement in (
            "import relay_engine.contracts.matrix_session as session",
            "from relay_engine.contracts.matrix_session import MatrixSession as session",
            "from ..contracts import matrix_session as session",
            "from ..contracts.matrix_session import MatrixSession as session",
        ):
            with self.subTest(statement=statement):
                source = f"if TYPE_CHECKING:\n    {statement}"

                violations = check_imports(source, "relay_engine.clients.matrix_e2ee")

                self.assertEqual(violations, ())

    def test_accepts_import_when_legacy_adapters_keep_their_existing_sdk_paths(self) -> None:
        """Given legacy adapters; When using Apprise or storageless source SDKs; Then allow."""
        examples = (
            ("clients.apprise_client", "import apprise as sdk\nfrom apprise import NotifyBase"),
            ("sources.http", "import httpx as sdk\nfrom httpx import AsyncClient"),
            ("sources.ws_json", "import websockets as sdk\nfrom websockets.asyncio.client "
             "import connect"),
        )
        for module, source in examples:
            with self.subTest(module=module):
                violations = check_imports(source, f"relay_engine.{module}")

                self.assertEqual(violations, ())

    def test_rejects_client_nio_edge_when_injected_into_a_repository_snapshot(self) -> None:
        """Given a copied source tree; When injecting Client-to-nio; Then the full scan fails."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        with TemporaryDirectory() as directory:
            root = Path(directory) / "src"
            copytree(source_root, root)
            (root / "relay_engine" / "clients" / "matrix_boundary_probe.py").write_text(
                "import nio as matrix", encoding="utf-8",
            )

            violations = scan_tree(root)

        self.assertIn(
            "relay_engine.clients.matrix_boundary_probe:1: forbidden import nio", violations,
        )
