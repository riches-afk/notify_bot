from unittest import TestCase

from pydantic import BaseModel, JsonValue, ValidationError

from relay_engine.domain import processor_options
from relay_engine.infrastructure import plugin_schemas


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
