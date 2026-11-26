import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

from tests.unit import test_cli

PRIVATE_CANARY: Final = "private-polymarket-tag-cli-input"
CANONICAL_OPTIONS: Final = "    options: {exclude_tag_ids: ['1', '21', '100639']}\n"
DUPLICATE_OPTIONS: Final = (
    "    options: {exclude_tag_ids: ['100639', '21', '1', '21', '100639']}\n"
)


def write_configuration(root: Path, options: tuple[str, str]) -> Path:
    database = root / f"missing-db-{PRIVATE_CANARY}" / "relay.db"
    log = root / f"missing-log-{PRIVATE_CANARY}" / "relay.jsonl"
    path = root / "polymarket.yaml"
    path.write_text(
        "schema_version: 1\n"
        f"storage: {{sqlite_path: {json.dumps(str(database))}}}\n"
        f"engine: {{log_file: {json.dumps(str(log))}}}\n"
        "sources:\n"
        "  - id: top10\n"
        "    plugin: polymarket_top10\n"
        f"{options[0]}"
        "  - id: top10_secondary\n"
        "    plugin: polymarket_top10\n"
        f"{options[1]}",
        encoding="utf-8",
    )
    return path


class PolymarketTagCliTests(TestCase):
    def assert_paths_remain_cold(self, path: Path) -> None:
        """Missing parents exclude DB, WAL/SHM, owner lock, status sidecar and log artifacts."""
        root = path.parent
        self.assertFalse((root / f"missing-db-{PRIVATE_CANARY}").exists())
        self.assertFalse((root / f"missing-log-{PRIVATE_CANARY}").exists())
        self.assertEqual(list(root.iterdir()), [path])

    def test_preserves_hash_when_tag_policies_use_defaults_duplicates_or_aliases(self) -> None:
        cases = (
            ("omitted-options", ("", "")),
            ("empty-options", ("    options: {}\n", "    options: {}\n")),
            ("empty-exclusions", (
                "    options: {exclude_tag_ids: []}\n",
                "    options: {exclude_tag_ids: []}\n",
            )),
            ("canonical", (CANONICAL_OPTIONS, CANONICAL_OPTIONS)),
            ("duplicates-reordered", (DUPLICATE_OPTIONS, DUPLICATE_OPTIONS)),
            ("different-policies", (
                "    options: {exclude_tag_ids: ['7']}\n",
                "    options: {exclude_tag_ids: ['42', '2']}\n",
            )),
            ("anchor-alias", (
                "    options: &tag_options\n"
                "      exclude_tag_ids: ['100639', '21', '1', '21']\n",
                "    options: *tag_options\n",
            )),
        )
        outputs: list[str] = []
        for label, options in cases:
            with (
                self.subTest(case=label),
                TemporaryDirectory(prefix="polymarket-tag-cli-")
                as directory,
            ):
                # Given unique paths under the coordinator's runtime TMPDIR.
                path = write_configuration(Path(directory), options)

                # When the actual CLI validates this configuration in a new process.
                result = test_cli.CliTests().invoke(("config", "check", "-c", str(path)))

                # Then only the routing hash is exposed and every configured sink stays cold.
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(
                    result.stdout, r"\Aconfiguration valid: sha256=[0-9a-f]{64}\n\Z",
                )
                self.assertEqual(result.stderr, "")
                self.assertNotIn(PRIVATE_CANARY, result.stdout + result.stderr)
                self.assert_paths_remain_cold(path)
                outputs.append(result.stdout)

        self.assertEqual(len(set(outputs)), 1)

    def test_rejects_policy_when_yaml_types_or_canonical_boundaries_are_invalid(self) -> None:
        invalid_yaml = (
            ("outer-null", "null"),
            ("outer-boolean", "true"),
            ("outer-number", "21"),
            ("outer-float", "1.0"),
            ("outer-string", "'1'"),
            ("outer-private-string", json.dumps(PRIVATE_CANARY)),
            ("outer-mapping", f"{{id: {PRIVATE_CANARY}}}"),
            ("item-number-one", "[1]"),
            ("item-number-twenty-one", "[21]"),
            ("item-number-large", "[100639]"),
            ("item-hexadecimal", "[0x15]"),
            ("item-octal", "[025]"),
            ("item-binary", "[0b10101]"),
            ("item-sexagesimal", "[1:00]"),
            ("item-number-underscores", "[1_000]"),
            ("item-number-sign", "[+1]"),
            ("item-number-leading-zero", "[01]"),
            ("item-true", "[true]"),
            ("item-false", "[false]"),
            ("item-yaml-boolean", "[yes]"),
            ("item-null", "[null]"),
            ("item-implicit-null", "[~]"),
            ("item-float", "[1.0]"),
            ("item-exponent", "[1.0e+2]"),
            ("item-list", "[['1']]"),
            ("item-mapping", f"[{{id: {PRIVATE_CANARY}}}]"),
            ("item-private-string", json.dumps([PRIVATE_CANARY])),
        )
        invalid_strings = (
            "", "0", "01", "+1", "-1", " 1", "1 ", "\t1", "1\t", "1\n", "\n1",
            "1.0", "\u0661", "\uff11",
        )
        cases = (*invalid_yaml, *(
            (f"noncanonical-string-{index}", json.dumps([value]))
            for index, value in enumerate(invalid_strings)
        ))
        for label, value in cases:
            with (
                self.subTest(case=label),
                TemporaryDirectory(prefix="polymarket-tag-cli-")
                as directory,
            ):
                # Given one invalid value and an otherwise valid configuration.
                options = f"    options:\n      exclude_tag_ids: {value}\n"
                path = write_configuration(Path(directory), (options, ""))

                # When the real config-check command loads the YAML in a fresh process.
                result = test_cli.CliTests().invoke(("config", "check", "-c", str(path)))

                # Then validation fails at the policy boundary without exposing private input.
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertRegex(
                    result.stderr,
                    r"\Ainvalid configuration at sources\.0\.options\.exclude_tag_ids"
                    r"(?:\.0)?: invalid value\n\Z",
                )
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn(PRIVATE_CANARY, result.stdout + result.stderr)
                self.assert_paths_remain_cold(path)
