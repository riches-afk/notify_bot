from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.architecture.import_rules import check_imports, scan_tree


class PhaseOneBoundaries(TestCase):
    def test_rejects_import_when_application_uses_composition_or_drivers(self) -> None:
        """Given orchestration; When bypassing its ports; Then reject reverse/driver imports."""
        for dependency in ("relay_engine.cli", "relay_engine.bootstrap", "sqlite3", "apprise"):
            for statement in (f"import {dependency}", f"from {dependency} import value"):
                with self.subTest(statement=statement):
                    violations = check_imports(statement, "relay_engine.application.config_check")

                    self.assertTrue(violations)

    def test_rejects_algorithm_when_composition_contains_validation(self) -> None:
        """Given CLI/bootstrap; When embedding a validation loop; Then reject business logic."""
        source = "def validate(items):\n    for item in items:\n        item.validate()"

        violations = check_imports(source, "relay_engine.cli")

        self.assertTrue(violations)

    def test_reports_failure_when_forbidden_file_is_injected_into_tree(self) -> None:
        """Given a temporary source tree; When scanning a forbidden edge; Then fail the scan."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "relay_engine" / "sources"
            package.mkdir(parents=True)
            (package / "injected.py").write_text(
                "from relay_engine.clients import adapter", encoding="utf-8"
            )

            violations = scan_tree(root)

        self.assertEqual(len(violations), 1)
