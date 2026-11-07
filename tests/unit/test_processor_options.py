from pathlib import Path
from unittest import TestCase

from pydantic import BaseModel, JsonValue, ValidationError

from relay_engine.domain import processor_options
from relay_engine.infrastructure import plugin_schemas
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ProcessorOptionTests(TestCase):
    def test_preserves_schema_identity_when_legacy_consumers_import_options(self) -> None:
        """Given both import paths; When resolving schemas; Then share actual model types."""
        schemas = (
            (processor_options.JsonToTextOptions, plugin_schemas.JsonToTextOptions),
            (processor_options.KeywordOptions, plugin_schemas.KeywordOptions),
            (processor_options.JsonFieldOptions, plugin_schemas.JsonFieldOptions),
            (processor_options.ReplaceOptions, plugin_schemas.ReplaceOptions),
            (processor_options.PrefixOptions, plugin_schemas.PrefixOptions),
            (processor_options.CompactOptions, plugin_schemas.CompactOptions),
        )

        for domain_schema, legacy_schema in schemas:
            with self.subTest(schema=domain_schema.__name__):
                self.assertIs(legacy_schema, domain_schema)

    def test_normalizes_options_when_lists_and_quoted_booleans_are_supplied(self) -> None:
        """Given shipped inputs; When parsing domain schemas; Then keep coercion/defaults."""
        options = processor_options.KeywordOptions.model_validate(
            {"keywords": ["notice"], "case_sensitive": "false"}
        )

        normalized = options.model_dump()

        self.assertEqual(
            normalized, {"keywords": ("notice",), "case_sensitive": False, "exclude": False}
        )

    def test_rejects_extra_fields_when_each_processor_schema_is_validated(self) -> None:
        """Given unknown option fields; When parsing any processor schema; Then forbid extras."""
        schemas: tuple[tuple[type[BaseModel], dict[str, JsonValue]], ...] = (
            (processor_options.JsonToTextOptions, {"template": "{title}"}),
            (processor_options.KeywordOptions, {"keywords": ["notice"]}),
            (processor_options.JsonFieldOptions, {"path": "status", "operator": "exists"}),
            (processor_options.ReplaceOptions, {"old": "old", "new": "new"}),
            (processor_options.PrefixOptions, {"prefix": "notice: "}),
            (processor_options.CompactOptions, {}),
        )

        for schema, options in schemas:
            with self.subTest(schema=schema.__name__), self.assertRaises(ValidationError):
                schema.model_validate({**options, "unexpected": True})

    def test_keeps_shipped_snapshot_hash_when_processor_schemas_move(self) -> None:
        """Given Phase 2 hashes; When parsing the same inputs; Then preserve canonical bytes."""
        example = Path(__file__).resolve().parents[2] / "configs/relay.example.yaml"
        cases = (
            (MINIMAL, "f012c703cb89d0dd89d9d20c8d1ee6578accbf265d6771bfb502ed9e43fc5bcf"),
            (example.read_text(encoding="utf-8"),
             "bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94"),
        )

        for document, expected_hash in cases:
            with self.subTest(expected_hash=expected_hash):
                parsed = parse_configuration(document, builtin_registry(), ENVIRONMENT)

                self.assertEqual(parsed.snapshot.config_hash, expected_hash)
