from asyncio import CancelledError
from dataclasses import asdict
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.models import InboundMessage, JsonContent, TextContent
from relay_engine.domain.processing_evaluation import PipelineFailed, PipelineReturned
from relay_engine.domain.processing_trace import ProcessorDecision
from relay_engine.domain.processor_options import JsonToTextOptions, KeywordOptions, PrefixOptions
from relay_engine.processing.pipeline import evaluate_pipeline, run_pipeline
from relay_engine.processing.processors import JsonToText, KeywordFilter, TextPrefix
from tests.unit.processing_evaluation_fixture import FalsyRoutingError, RaiseProcessing
from tests.unit.processing_fixture import MutateView, RememberMessage, inbound


class PipelineEvaluationTests(IsolatedAsyncioTestCase):
    async def test_records_kind_changes_when_processors_keep_content(self) -> None:
        """Given real transforms; When evaluated; Then record ordered content kinds only."""
        message = inbound(JsonContent(value={"title": "private-payload"}))
        seen: list[InboundMessage] = []
        processors = (
            JsonToText(JsonToTextOptions(template="{title}")),
            TextPrefix(PrefixOptions(prefix="private-prefix: ")),
            RememberMessage(seen),
        )

        result = await evaluate_pipeline(message, processors, trace_limit=8)

        assert isinstance(result, PipelineReturned)
        self.assertEqual(result.content, TextContent(text="private-prefix: private-payload"))
        self.assertEqual(len(seen), 1)
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            ProcessorDecision(1, "keep", "json", "text"),
            ProcessorDecision(2, "keep", "text", "text"),
            ProcessorDecision(3, "keep", "text", "text"),
        ))
        self.assertNotIn("private-", repr(asdict(result.trace)))

    async def test_stops_execution_when_real_filter_drops_content(self) -> None:
        """Given a rejecting filter; When evaluated; Then record drop without later execution."""
        message = inbound(TextContent(text="body"))
        processors = (
            KeywordFilter(KeywordOptions(keywords=("absent",))),
            RaiseProcessing(FalsyRoutingError("processor_failed")),
        )

        result = await evaluate_pipeline(message, processors, trace_limit=4)

        assert isinstance(result, PipelineReturned)
        self.assertIsNone(result.content)
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (ProcessorDecision(1, "drop", "text"),))
        self.assertEqual(result.trace.omitted, 0)

    async def test_preserves_error_identity_when_expected_failure_is_returned(self) -> None:
        """Given a falsy expected error; When evaluated; Then retain it outside the safe trace."""
        error = FalsyRoutingError("processor_failed")

        result = await evaluate_pipeline(
            inbound(TextContent(text="body")), (RaiseProcessing(error),), trace_limit=4,
        )

        assert isinstance(result, PipelineFailed)
        self.assertIs(result.error, error)
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            ProcessorDecision(1, "error", "text", error_code="processor_failed"),
        ))

    async def test_raises_original_error_when_legacy_pipeline_is_used(self) -> None:
        """Given a falsy expected error; When using the old API; Then raise that exact object."""
        error = FalsyRoutingError("processor_failed")

        with self.assertRaises(FalsyRoutingError) as raised:
            await run_pipeline(inbound(TextContent(text="body")), (RaiseProcessing(error),))

        self.assertIs(raised.exception, error)

    async def test_propagates_fault_identity_when_failure_is_not_expected(self) -> None:
        """Given cancellation or a plugin bug; When evaluated; Then do not turn it into a value."""
        for error in (CancelledError(), RuntimeError("private-plugin-fault")):
            with self.subTest(error_type=type(error)):
                with self.assertRaises(type(error)) as raised:
                    await evaluate_pipeline(
                        inbound(TextContent(text="body")), (RaiseProcessing(error),), trace_limit=4,
                    )

                self.assertIs(raised.exception, error)

    async def test_executes_remaining_processors_when_trace_budget_is_exhausted(self) -> None:
        """Given a one-decision budget; When three transforms run; Then all content flows."""
        prefix = TextPrefix(PrefixOptions(prefix="x"))

        result = await evaluate_pipeline(
            inbound(TextContent(text="body")), (prefix, prefix, prefix), trace_limit=1,
        )

        assert isinstance(result, PipelineReturned)
        self.assertEqual(result.content, TextContent(text="xxxbody"))
        assert result.trace is not None
        self.assertEqual(len(result.trace.decisions), 1)
        self.assertEqual(result.trace.omitted, 2)

    async def test_avoids_trace_construction_when_tracing_is_disabled(self) -> None:
        """Given the default budget; When evaluated; Then no trace or decisions are allocated."""
        message = inbound(TextContent(text="body"))
        with patch("relay_engine.processing.pipeline.TraceBuffer", side_effect=AssertionError):
            result = await evaluate_pipeline(message, (TextPrefix(PrefixOptions(prefix="x")),))

        assert isinstance(result, PipelineReturned)
        self.assertEqual(result.content, TextContent(text="xbody"))
        self.assertIsNone(result.trace)

    async def test_preserves_owned_views_when_traced_plugin_mutates_input(self) -> None:
        """Given a mutator followed by an observer; When evaluated; Then preserve identity."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        before = message.model_copy(deep=True)
        seen: list[InboundMessage] = []

        result = await evaluate_pipeline(
            message, (MutateView(), RememberMessage(seen)), trace_limit=8,
        )

        assert isinstance(result, PipelineReturned)
        self.assertEqual(message, before)
        self.assertEqual(seen, [before.model_copy(update={
            "content": JsonContent(value={"step": "returned"}),
        })])
        self.assertEqual(result.content, JsonContent(value={"step": "returned"}))
