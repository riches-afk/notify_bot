from unittest import IsolatedAsyncioTestCase, TestCase

from pydantic import ValidationError

from relay_engine.contracts.plugins import PluginFactory, ProcessorPluginCapabilities
from relay_engine.contracts.processing import Processor
from relay_engine.domain.models import Content, ContentKind, JsonContent, JsonValue, TextContent
from relay_engine.domain.processor_options import (
    CompactOptions,
    JsonFieldOptions,
    JsonToTextOptions,
    KeywordOptions,
    PrefixOptions,
    ReplaceOptions,
)
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing.factories import (
    JSON_COMPACT_FACTORY,
    JSON_FIELD_FILTER_FACTORY,
    JSON_TO_TEXT_FACTORY,
    KEYWORD_FILTER_FACTORY,
    TEXT_PREFIX_FACTORY,
    TEXT_REPLACE_FACTORY,
)
from tests.unit.processing_fixture import inbound


class ProcessorTests(IsolatedAsyncioTestCase):
    async def test_filters_keywords_when_any_substring_matches(self) -> None:
        """Given keyword options; When processing text; Then apply ANY, exclusion and casefold."""
        cases = (
            (KeywordOptions(keywords=("absent", "ready")), "already ready", True),
            (KeywordOptions(keywords=("READY",)), "ready", False),
            (KeywordOptions(keywords=("ready",)), "other", False),
            (KeywordOptions(keywords=("ready",), exclude=True), "ready", False),
            (KeywordOptions(keywords=("ready",), exclude=True), "other", True),
            (KeywordOptions(keywords=("STRASSE",), case_sensitive=False), "Straße", True),
            (KeywordOptions(keywords=("ß",), case_sensitive=False), "SS", True),
            (KeywordOptions(keywords=("STRASSE",), case_sensitive=False, exclude=True),
             "Straße", False),
        )
        for options, text, passes in cases:
            message = inbound(TextContent(text=text))
            processor = KEYWORD_FILTER_FACTORY.create(options)
            with self.subTest(options=options):
                result = await processor.process(message)

                self.assertEqual(result, message.content if passes else None)

    async def test_filters_json_when_shared_predicate_matches(self) -> None:
        """Given field options; When processing JSON; Then preserve missing/null/type rules."""
        cases: tuple[tuple[JsonFieldOptions, JsonValue, bool], ...] = (
            (JsonFieldOptions(path="nested.value", operator="exists"), {"value": None}, True),
            (JsonFieldOptions(path="nested.value", operator="exists"), {}, False),
            (JsonFieldOptions(path="nested.value", operator="equals", value=None),
             {"value": None}, True),
            (JsonFieldOptions(path="nested.value", operator="equals", value=None), {}, False),
            (JsonFieldOptions(path="nested.value", operator="equals", value=1),
             {"value": True}, False),
            (JsonFieldOptions(path="nested.value", operator="in", values=(1, None)),
             {"value": 1.0}, True),
            (JsonFieldOptions(path="nested.value", operator="in", values=(1,)),
             {"value": True}, False),
        )
        for options, value, passes in cases:
            message = inbound(JsonContent(value={"nested": value}))
            processor = JSON_FIELD_FILTER_FACTORY.create(options)
            with self.subTest(options=options, value=value):
                result = await processor.process(message)

                self.assertEqual(result, message.content if passes else None)

    async def test_replaces_all_literals_when_text_contains_regex_characters(self) -> None:
        """Given repeated literal metacharacters; When replacing; Then never interpret regex."""
        processor = TEXT_REPLACE_FACTORY.create(ReplaceOptions(old=".*", new="\\1"))

        result = await processor.process(inbound(TextContent(text=".* x .*")))

        self.assertEqual(result, TextContent(text="\\1 x \\1"))

    async def test_prefixes_literally_when_prefix_contains_template_syntax(self) -> None:
        """Given a literal prefix; When processing; Then prepend it without interpolation."""
        factory: PluginFactory[PrefixOptions, Processor] = TEXT_PREFIX_FACTORY
        processor = factory.create(PrefixOptions(prefix="{source} $literal "))

        result = await processor.process(inbound(TextContent(text="ready")))

        self.assertEqual(result, TextContent(text="{source} $literal ready"))

    async def test_preserves_presentation_when_keyword_filter_accepts_text(self) -> None:
        """Given presented text; When a keyword filter accepts it; Then retain its spans."""
        content = TextContent.model_validate_json(
            '{"text":"ready","presentation":{"spans":[{"text":"ready","bold":true}]}}'
        )
        for options in (KeywordOptions(keywords=("ready",)),
                        KeywordOptions(keywords=("READY",), case_sensitive=False),
                        KeywordOptions(keywords=("absent",), exclude=True)):
            with self.subTest(options=options):
                result = await KEYWORD_FILTER_FACTORY.create(options).process(inbound(content))

                self.assertEqual(result, content)

    async def test_preserves_presentation_when_text_transform_is_a_noop(self) -> None:
        """Given presented text; When prefix or replacement changes nothing; Then retain spans."""
        content = TextContent.model_validate_json(
            '{"text":"ready","presentation":{"spans":[{"text":"ready","bold":true}]}}'
        )
        processors = (
            TEXT_PREFIX_FACTORY.create(PrefixOptions(prefix="")),
            TEXT_REPLACE_FACTORY.create(ReplaceOptions(old="absent", new="changed")),
            TEXT_REPLACE_FACTORY.create(ReplaceOptions(old="ready", new="ready")),
        )
        for processor in processors:
            with self.subTest(processor=processor):
                result = await processor.process(inbound(content))

                self.assertEqual(result, content)

    async def test_discards_presentation_when_text_transform_changes_text(self) -> None:
        """Given presented text; When a transform changes text; Then discard stale spans."""
        content = TextContent.model_validate_json(
            '{"text":"ready","presentation":{"spans":[{"text":"ready","bold":true}]}}'
        )
        cases: tuple[tuple[Processor, str], ...] = (
            (TEXT_PREFIX_FACTORY.create(PrefixOptions(prefix="now ")), "now ready"),
            (TEXT_REPLACE_FACTORY.create(ReplaceOptions(old="ready", new="done")), "done"),
        )
        for processor, text in cases:
            with self.subTest(processor=processor):
                result = await processor.process(inbound(content))

                self.assertEqual(result, TextContent(text=text))

    async def test_compacts_canonically_when_json_contains_unicode_and_nested_keys(self) -> None:
        """Given unordered Unicode JSON; When compacting; Then sort recursively without escapes."""
        processor = JSON_COMPACT_FACTORY.create(CompactOptions())
        message = inbound(JsonContent(value={"z": [True, None], "a": {"中": "文", "b": 2}}))

        result = await processor.process(message)

        self.assertEqual(result, TextContent(text='{"a":{"b":2,"中":"文"},"z":[true,null]}'))

    async def test_serializes_scalar_when_compact_input_is_not_an_object(self) -> None:
        """Given scalar or array JSON; When compacting; Then emit canonical JSON text."""
        cases: tuple[tuple[JsonValue, str], ...] = (
            (None, "null"), (True, "true"), (1.25, "1.25"), ("中", '"中"'),
            ([1, False], "[1,false]"),
        )
        for value, expected in cases:
            processor = JSON_COMPACT_FACTORY.create(CompactOptions())
            with self.subTest(value=value):
                result = await processor.process(inbound(JsonContent(value=value)))

                self.assertEqual(result, TextContent(text=expected))

    async def test_renders_fields_when_template_has_escaped_braces(self) -> None:
        """Given simple fields of each JSON kind; When rendering; Then keep strings verbatim."""
        processor = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(
            template="{{{title}}} {null} {flag} {number} {array} {obj} {title}"
        ))
        message = inbound(JsonContent(value={
            "title": "中 {number}", "null": None, "flag": False, "number": 2,
            "array": [True, "文"], "obj": {"z": 0, "a": 1},
        }))

        result = await processor.process(message)

        self.assertEqual(result, TextContent(
            text='{中 {number}} null false 2 [true,"文"] {"a":1,"z":0} 中 {number}'
        ))

    async def test_renders_literals_when_scalar_json_has_no_field_placeholders(self) -> None:
        """Given a literal-only template and scalar JSON; When rendering; Then unescape braces."""
        processor = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{{literal}}"))

        result = await processor.process(inbound(JsonContent(value=None)))

        self.assertEqual(result, TextContent(text="{literal}"))

    async def test_raises_typed_error_when_template_field_is_missing(self) -> None:
        """Given missing fields or scalar JSON; When rendering a field; Then reject safely."""
        values: tuple[JsonValue, ...] = ({"other": "payload"}, None, [], "text")
        for value in values:
            processor = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{missing}"))
            with self.subTest(value=value):
                with self.assertRaises(RoutingError) as raised:
                    await processor.process(inbound(JsonContent(value=value)))

                self.assertEqual(raised.exception.code, "template_missing_field")

    async def test_raises_typed_error_when_processor_receives_wrong_kind(self) -> None:
        """Given every builtin with the other content kind; When processing; Then reject it."""
        cases: tuple[tuple[Processor, Content], ...] = (
            (KEYWORD_FILTER_FACTORY.create(KeywordOptions(keywords=("x",))), JsonContent(value={})),
            (JSON_FIELD_FILTER_FACTORY.create(JsonFieldOptions(path="x", operator="exists")),
             TextContent(text="x")),
            (TEXT_REPLACE_FACTORY.create(ReplaceOptions(old="x", new="y")), JsonContent(value={})),
            (JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="literal")),
             TextContent(text="x")),
            (TEXT_PREFIX_FACTORY.create(PrefixOptions(prefix="x")), JsonContent(value={})),
            (JSON_COMPACT_FACTORY.create(CompactOptions()), TextContent(text="x")),
        )
        for processor, content in cases:
            with self.subTest(processor=processor):
                with self.assertRaises(RoutingError) as raised:
                    await processor.process(inbound(content))

                self.assertEqual(raised.exception.code, "processor_input_kind")


class ProcessorSchemaTests(TestCase):
    def test_rejects_template_when_syntax_exceeds_simple_named_fields(self) -> None:
        """Given expressions, format specs or broken braces; When parsing options; Then reject."""
        templates = ("{a.b}", "{a[0]}", "{a!r}", "{a:>4}", "{}", "{", "}", "{0}",
                     "${ENV:SECRET}", "{a:{width}}")
        for template in templates:
            with self.subTest(template=template), self.assertRaises(ValidationError):
                JsonToTextOptions(template=template)

    def test_advertises_capabilities_when_builtin_factories_are_inspected(self) -> None:
        """Given runnable factories; When inspecting metadata; Then expose the frozen API."""
        text_kinds: frozenset[ContentKind] = frozenset({"text"})
        json_kinds: frozenset[ContentKind] = frozenset({"json"})
        cases = (
            (KEYWORD_FILTER_FACTORY, KeywordOptions, text_kinds, text_kinds),
            (JSON_FIELD_FILTER_FACTORY, JsonFieldOptions, json_kinds, json_kinds),
            (TEXT_REPLACE_FACTORY, ReplaceOptions, text_kinds, text_kinds),
            (JSON_TO_TEXT_FACTORY, JsonToTextOptions, json_kinds, text_kinds),
            (TEXT_PREFIX_FACTORY, PrefixOptions, text_kinds, text_kinds),
            (JSON_COMPACT_FACTORY, CompactOptions, json_kinds, text_kinds),
        )
        for factory, schema, inputs, outputs in cases:
            with self.subTest(schema=schema):
                metadata = (factory.api_version, factory.distribution_version,
                            factory.options_schema, factory.capabilities)

                self.assertEqual(metadata, (
                    1, "0.1.0", schema,
                    ProcessorPluginCapabilities(inputs, outputs),
                ))
