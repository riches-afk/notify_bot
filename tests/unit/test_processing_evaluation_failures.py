from asyncio import CancelledError
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.routing import CompiledRoutingConfig
from relay_engine.domain.models import JsonContent, TextContent
from relay_engine.domain.processing_evaluation import RoutingFailed
from relay_engine.domain.processing_trace import ProcessorDecision, RouteDecision
from relay_engine.domain.processor_options import PrefixOptions
from relay_engine.domain.routing import RoutingTarget
from relay_engine.processing.processors import TextPrefix
from relay_engine.processing.router import PureRouter
from tests.unit.processing_evaluation_fixture import FalsyRoutingError, RaiseProcessing
from tests.unit.processing_fixture import compiled_route, inbound


class RoutingEvaluationFailureTests(IsolatedAsyncioTestCase):
    async def test_returns_original_error_when_later_route_fails(self) -> None:
        """Given fanout then a falsy error; When evaluated; Then retain no partial intents."""
        message = inbound(TextContent(text="body"))
        error = FalsyRoutingError("processor_failed")
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("success", (), (target,)),
            compiled_route("failure", (RaiseProcessing(error),), (target,)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=8)

        assert isinstance(result, RoutingFailed)
        self.assertIs(result.error, error)
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            RouteDecision("success", "fanout", intent_count=1),
            ProcessorDecision(
                1, "error", "text", route_id="failure", error_code="processor_failed",
            ),
            RouteDecision("failure", "error", error_code="processor_failed"),
        ))

    async def test_raises_original_error_when_legacy_router_is_used(self) -> None:
        """Given an expected error; When using route; Then propagate that exact error object."""
        message = inbound(TextContent(text="body"))
        error = FalsyRoutingError("processor_failed")
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("failure", (RaiseProcessing(error),)),
        ))

        with self.assertRaises(FalsyRoutingError) as raised:
            await PureRouter().route(message, config)

        self.assertIs(raised.exception, error)

    async def test_rejects_snapshot_when_historical_hash_does_not_match(self) -> None:
        """Given a wrong historical snapshot; When evaluated; Then reject before any processor."""
        message = inbound(TextContent(text="body"))
        config = CompiledRoutingConfig("b" * 64, (
            compiled_route("unreached", (RaiseProcessing(RuntimeError("must not execute")),)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=8)

        assert isinstance(result, RoutingFailed)
        self.assertEqual(result.error.code, "snapshot_incompatible")
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, ())

    async def test_records_target_error_when_pipeline_kind_is_incompatible(self) -> None:
        """Given a JSON-only target; When text reaches it; Then report the safe route error."""
        message = inbound(TextContent(text="private-body"))
        target = RoutingTarget("target", "client", {"token": "private-destination"},
                               frozenset({"json"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route", (), (target,)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=8)

        assert isinstance(result, RoutingFailed)
        self.assertEqual(result.error.code, "plugin_incompatible")
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            RouteDecision("route", "error", error_code="plugin_incompatible"),
        ))

    async def test_records_real_processor_error_when_input_kind_is_wrong(self) -> None:
        """Given JSON to a real text processor; When evaluated; Then preserve the expected code."""
        message = inbound(JsonContent(value={"secret": "private-value"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route", (TextPrefix(PrefixOptions(prefix="x")),)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=1)

        assert isinstance(result, RoutingFailed)
        self.assertEqual(result.error.code, "processor_input_kind")
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            ProcessorDecision(
                1, "error", "json", route_id="route", error_code="processor_input_kind",
            ),
        ))
        self.assertEqual(result.trace.omitted, 1)

    async def test_propagates_fault_identity_when_plugin_cancels_or_crashes(self) -> None:
        """Given cancellation or a plugin fault; When evaluated; Then propagate unchanged."""
        message = inbound(TextContent(text="body"))
        for error in (CancelledError(), RuntimeError("private-plugin-fault")):
            config = CompiledRoutingConfig(message.route_config_hash, (
                compiled_route("route", (RaiseProcessing(error),)),
            ))
            with self.subTest(error_type=type(error)):
                with self.assertRaises(type(error)) as raised:
                    await PureRouter().evaluate(message, config, trace_limit=8)

                self.assertIs(raised.exception, error)
