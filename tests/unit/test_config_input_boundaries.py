import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

import yaml

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.yaml_loader import load_yaml
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL

ROOT: Final = Path(__file__).resolve().parents[2]
PRIVATE_MARKER: Final = "yaml-boundary-private-input"
DEEP_YAML: Final = (
    "private_boundary: " + "[" * 500 + f'"{PRIVATE_MARKER}"' + "]" * 500
)
SURROGATE_YAML: Final = tuple(
    MINIMAL.replace('"{title}"', f'"{PRIVATE_MARKER}{escape}{{title}}"')
    for escape in (r"\uD800", r"\uDFFF")
) + tuple(
    MINIMAL.replace(
        "      external_id_path: id",
        f'      headers: {{"{PRIVATE_MARKER}{escape}": "{value}"}}\n'
        "      external_id_path: id",
    )
    for escape, value in (
        (r"\uD800", PRIVATE_MARKER),
        (r"\uDFFF", PRIVATE_MARKER),
        (r"\uD800", "${ENV:PRIVATE_BOUNDARY}"),
    )
)


class ConfigurationInputBoundaryTests(TestCase):
    def invoke_check(self, text: str) -> subprocess.CompletedProcess[str]:
        with TemporaryDirectory(prefix="phase1-yaml-boundaries-") as directory:
            path = Path(directory) / "input.yaml"
            path.write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-m", "relay_engine", "config", "check", "-c", str(path)],
                cwd=ROOT,
                env={**os.environ, **ENVIRONMENT, "PYTHONPATH": str(ROOT / "src")},
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )

    def test_rejects_yaml_when_syntactic_depth_is_500(self) -> None:
        """Given deeply nested YAML; When loading; Then reject before recursion overflows."""
        texts = (DEEP_YAML, "{private: " * 500 + PRIVATE_MARKER + "}" * 500)

        for text in texts:
            with self.subTest(shape=text[0]):
                with self.assertRaises(ConfigurationError) as raised:
                    load_yaml(text)

                self.assertEqual(raised.exception.path, "yaml")
                self.assertNotIn(PRIVATE_MARKER, str(raised.exception))

    def test_rejects_yaml_when_escaped_surrogates_occur_in_keys_or_values(self) -> None:
        """Given escaped surrogates; When loading; Then reject keys and values safely."""
        for index, text in enumerate(SURROGATE_YAML):
            with self.subTest(case=index):
                with self.assertRaises(ConfigurationError) as raised:
                    load_yaml(text)

                self.assertEqual(raised.exception.path, "yaml")
                self.assertNotIn(PRIVATE_MARKER, str(raised.exception))
                str(raised.exception).encode("utf-8")

    def test_rejects_configuration_when_boundary_inputs_are_invalid(self) -> None:
        """Given invalid YAML inputs; When parsing config; Then report only a safe YAML error."""
        for index, text in enumerate((DEEP_YAML, *SURROGATE_YAML)):
            with self.subTest(case=index):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(text, builtin_registry(), ENVIRONMENT)

                self.assertEqual(raised.exception.path, "yaml")
                self.assertNotIn(PRIVATE_MARKER, str(raised.exception))
                str(raised.exception).encode("utf-8")

    def test_cli_fails_safely_when_boundary_inputs_are_invalid(self) -> None:
        """Given private invalid input; When checking a fresh CLI; Then exit 1 safely."""
        for index, text in enumerate((DEEP_YAML, *SURROGATE_YAML)):
            with self.subTest(case=index):
                result = self.invoke_check(text)

                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.strip())
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn(PRIVATE_MARKER, result.stderr)
                for credential in ENVIRONMENT.values():
                    self.assertNotIn(credential, result.stderr)

    def test_preserves_json_depth_boundary_when_yaml_is_acyclic(self) -> None:
        """Given the existing depth limit; When loading its boundary; Then accept 64, reject 65."""
        for depth in (64, 65):
            text = "[" * depth + "0" + "]" * depth
            with self.subTest(depth=depth):
                if depth == 65:
                    with self.assertRaises(ConfigurationError):
                        load_yaml(text)
                else:
                    document = load_yaml(text)

                    self.assertEqual(json.dumps(document).count("["), depth)

    def test_rejects_yaml_when_alias_graph_is_too_deep_or_cyclic(self) -> None:
        """Given alias chains or cycles; When loading; Then reject without unbounded recursion."""
        chain = "level0: &level0 [0]\n" + "\n".join(
            f"level{index}: &level{index} [*level{index - 1}]" for index in range(1, 70)
        )
        texts = (chain, "&cycle [*cycle]", "&cycle {<<: *cycle}")

        for index, text in enumerate(texts):
            with self.subTest(case=index), self.assertRaises(ConfigurationError):
                load_yaml(text)

    def test_accepts_yaml_when_aliases_are_shared_without_cycles(self) -> None:
        """Given a shared shallow alias; When loading; Then retain both JSON values."""
        text = "first: &shared [value]\nsecond: *shared\n"

        document = load_yaml(text)

        self.assertEqual(document, {"first": ["value"], "second": ["value"]})

    def test_preserves_unicode_when_keys_and_values_are_valid(self) -> None:
        """Given BMP and supplementary Unicode; When loading; Then retain exact scalar values."""
        text = '"\u4e2d\U0001f642": ["caf\\u00e9", "\\U0001F642", \'\\uD800\']'

        document = load_yaml(text)

        self.assertEqual(document, {"\u4e2d\U0001f642": ["caf\u00e9", "\U0001f642", r"\uD800"]})

    def test_preserves_unicode_snapshot_when_configuration_is_valid(self) -> None:
        """Given a Unicode processor template; When parsing; Then produce UTF-8 snapshot JSON."""
        template = "\u4e2d\U0001f642 {title}"
        text = MINIMAL.replace('"{title}"', json.dumps(template, ensure_ascii=False))

        parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertIn(template, parsed.snapshot.rules_json)
        parsed.snapshot.rules_json.encode("utf-8")

    def test_cli_accepts_configuration_when_unicode_is_valid(self) -> None:
        """Given valid Unicode; When checking a fresh CLI; Then validate successfully."""
        text = MINIMAL.replace('"{title}"', '"\u4e2d\U0001f642 {title}"')

        result = self.invoke_check(text)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_keeps_global_safe_loader_when_private_limits_are_enforced(self) -> None:
        """Given private limits; When using global SafeLoader; Then retain its policy."""
        text = 'first: 1\nfirst: "\\uD800"\n'
        load_yaml("first: shallow")

        document = yaml.safe_load(text)

        self.assertEqual(document, {"first": "\ud800"})
