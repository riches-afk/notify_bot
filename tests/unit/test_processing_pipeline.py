from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import InboundMessage, JsonContent, TextContent
from relay_engine.domain.processor_options import (
    JsonToTextOptions,
    KeywordOptions,
    PrefixOptions,
    ReplaceOptions,
)
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing.factories import (
    JSON_TO_TEXT_FACTORY,
    KEYWORD_FILTER_FACTORY,
    TEXT_PREFIX_FACTORY,
    TEXT_REPLACE_FACTORY,
)
from relay_engine.processing.pipeline import run_pipeline
from tests.unit.processing_fixture import FailRouting, MutateView, RememberMessage, inbound


class PipelineTests(IsolatedAsyncioTestCase):
    async def test_applies_in_order_when_each_processor_consumes_previous_content(self) -> None:
        """Given a JSON-to-text chain; When executing; Then each step consumes its predecessor."""
        message = inbound(JsonContent(value={"title": "old old"}))
        processors = (
            JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{title}")),
            TEXT_REPLACE_FACTORY.create(ReplaceOptions(old="old", new="new")),
            TEXT_PREFIX_FACTORY.create(PrefixOptions(prefix="old: ")),
        )

        result = await run_pipeline(message, processors)

        self.assertEqual(result, TextContent(text="old: new new"))

    async def test_stops_chain_when_processor_filters_message(self) -> None:
        """Given a filter followed by a failure; When filtered; Then never execute the failure."""
        message = inbound(TextContent(text="other"))
        processors = (
            KEYWORD_FILTER_FACTORY.create(KeywordOptions(keywords=("ready",))), FailRouting(),
        )

        result = await run_pipeline(message, processors)

        self.assertIsNone(result)

    async def test_restores_identity_when_previous_plugin_mutates_its_owned_view(self) -> None:
        """Given a mutating plugin; When running the next; Then only returned content flows."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        before = message.model_copy(deep=True)
        seen: list[InboundMessage] = []
        observer = RememberMessage(seen)

        result = await run_pipeline(message, (MutateView(), observer))

        self.assertEqual(message, before)
        expected = before.model_copy(update={"content": JsonContent(value={"step": "returned"})})
        self.assertEqual(seen, [expected])
        self.assertEqual(result, JsonContent(value={"step": "returned"}))

    async def test_owns_result_when_plugin_keeps_its_returned_content_reference(self) -> None:
        """Given a retained view; When mutating it later; Then result/input stay owned."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        seen: list[InboundMessage] = []
        result = await run_pipeline(message, (RememberMessage(seen),))
        expected = message.content.model_copy(deep=True)
        borrowed = seen[0]

        await MutateView().process(borrowed)

        self.assertEqual(result, expected)
        self.assertEqual(message.content, expected)

    async def test_owns_text_view_when_plugin_bypasses_shallow_frozen_model(self) -> None:
        """Given frozen text; When a plugin bypasses freezing; Then input/result survive."""
        message = inbound(TextContent(text="original"))
        seen: list[InboundMessage] = []
        result = await run_pipeline(message, (RememberMessage(seen),))

        object.__setattr__(seen[0].content, "text", "mutated")

        self.assertEqual(result, TextContent(text="original"))
        self.assertEqual(message.content, TextContent(text="original"))

    async def test_owns_content_when_pipeline_has_no_processors(self) -> None:
        """Given an empty chain; When result JSON is mutated; Then the original remains pristine."""
        message = inbound(JsonContent(value={"status": "original"}))
        result = await run_pipeline(message, ())
        assert isinstance(result, JsonContent)
        assert isinstance(result.value, dict)

        result.value["status"] = "changed"

        self.assertEqual(message.content, JsonContent(value={"status": "original"}))

    async def test_propagates_typed_error_when_plugin_fails(self) -> None:
        """Given a typed processor failure; When executing; Then propagate its safe category."""
        message = inbound(TextContent(text="body"))

        with self.assertRaises(RoutingError) as raised:
            await run_pipeline(message, (FailRouting(),))

        self.assertEqual(raised.exception.code, "processor_failed")
