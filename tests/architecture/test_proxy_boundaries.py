from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

from tests.architecture.import_rules import check_imports, scan_tree

PROXY_MODULES: Final = (
    "aiohttp_socks", "aiohttp_socks.connector", "python_socks", "python_socks.async_.asyncio",
    "httpcore", "httpcore._backends.anyio",
)


class ProxyBoundaries(TestCase):
    def test_rejects_import_when_processing_uses_proxy_network_drivers(self) -> None:
        """Given pure processing; When importing proxy drivers; Then reject every spelling."""
        for dependency in PROXY_MODULES:
            for statement, imported in (
                (f"import {dependency} as driver", dependency),
                (f"from {dependency} import value as driver", f"{dependency}.value"),
                (f"from {dependency} import *", dependency),
            ):
                for line, source in (
                    (1, statement),
                    (2, f"def inspect():\n    {statement}"),
                    (2, f"if TYPE_CHECKING:\n    {statement}"),
                    (3, f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"),
                ):
                    with self.subTest(source=source):
                        violations = check_imports(source, "relay_engine.processing.rules")

                        self.assertEqual(violations, (
                            f"relay_engine.processing.rules:{line}: forbidden import {imported}",
                        ))

    def test_rejects_import_when_public_or_composition_layers_use_proxy_drivers(self) -> None:
        """Given non-driver layers; When importing proxy APIs; Then preserve their restrictions."""
        modules = (
            "domain.network", "contracts.source", "application.runtime", "bootstrap", "cli",
            "cli_arguments", "cli_operations", "cli_matrix", "cli_ctrl", "cli_ctrl_child",
        )
        for module in modules:
            for dependency in PROXY_MODULES:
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

    def test_rejects_each_driver_when_processing_imports_mix_multiple_aliases(self) -> None:
        """Given nested mixed aliases; When checking proxy imports; Then report each driver."""
        statements = (
            ("import json, aiohttp_socks as connector, python_socks as proxy",
             ("aiohttp_socks", "python_socks")),
            ("from aiohttp_socks import ProxyConnector as connector, ProxyError as error",
             ("aiohttp_socks.ProxyConnector", "aiohttp_socks.ProxyError")),
            ("from python_socks import ProxyType as kind, ProxyError as error",
             ("python_socks.ProxyType", "python_socks.ProxyError")),
            ("import json, httpcore as core, httpcore._backends.anyio as backend",
             ("httpcore", "httpcore._backends.anyio")),
            ("from httpcore import AsyncNetworkBackend as backend, AsyncNetworkStream as stream, "
             "AsyncConnectionPool as pool",
             ("httpcore.AsyncNetworkBackend", "httpcore.AsyncNetworkStream",
              "httpcore.AsyncConnectionPool")),
        )
        for statement, imported in statements:
            with self.subTest(statement=statement):
                source = f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"

                violations = check_imports(source, "relay_engine.processing.rules")

                self.assertEqual(violations, tuple(
                    f"relay_engine.processing.rules:3: forbidden import {dependency}"
                    for dependency in imported
                ))

    def test_accepts_import_when_network_driver_layers_use_proxy_drivers(self) -> None:
        """Given network-capable layers; When importing proxy drivers; Then keep them allowed."""
        for module in ("infrastructure.matrix_transport", "sources.ws_json", "clients.adapter"):
            for dependency in PROXY_MODULES:
                for statement in (
                    f"import {dependency} as driver",
                    f"from {dependency} import value as driver",
                    f"from {dependency} import *",
                ):
                    for source in (
                        statement,
                        f"def inspect():\n    {statement}",
                        f"if TYPE_CHECKING:\n    {statement}",
                    ):
                        with self.subTest(module=module, source=source):
                            violations = check_imports(source, f"relay_engine.{module}")

                            self.assertEqual(violations, ())

    def test_rejects_proxy_imports_when_injected_into_a_processing_snapshot(self) -> None:
        """Given a copied source tree; When injecting processing proxy imports; Then reject all."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        with TemporaryDirectory() as directory:
            root = Path(directory) / "src"
            copytree(source_root, root)
            (root / "relay_engine" / "processing" / "proxy_boundary_probe.py").write_text(
                "from aiohttp_socks import ProxyConnector\nfrom python_socks import ProxyType\n"
                "from httpcore import AsyncNetworkBackend\n"
                "import httpcore._backends.anyio as backend\n",
                encoding="utf-8",
            )

            violations = scan_tree(root)

        self.assertTrue({
            "relay_engine.processing.proxy_boundary_probe:1: forbidden import "
            "aiohttp_socks.ProxyConnector",
            "relay_engine.processing.proxy_boundary_probe:2: forbidden import "
            "python_socks.ProxyType",
            "relay_engine.processing.proxy_boundary_probe:3: forbidden import "
            "httpcore.AsyncNetworkBackend",
            "relay_engine.processing.proxy_boundary_probe:4: forbidden import "
            "httpcore._backends.anyio",
        }.issubset(violations), violations)
