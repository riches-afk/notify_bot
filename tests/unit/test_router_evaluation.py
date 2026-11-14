from dataclasses import asdict
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.routing import CompiledRoute, CompiledRoutingConfig
from relay_engine.domain.models import InboundMessage, JsonContent, TextContent
from relay_engine.domain.processing_evaluation import RoutingReturned
from relay_engine.domain.processing_trace import ProcessorDecision, RouteDecision
from relay_engine.domain.processor_options import KeywordOptions, PrefixOptions
from relay_engine.domain.routing import EqualsCondition, RoutePredicate, RoutingTarget
from relay_engine.processing.processors import KeywordFilter, TextPrefix
from relay_engine.processing.router import PureRouter
from tests.unit.processing_fixture import (
    FailRouting,
    MutateView,
    RememberMessage,
    compiled_route,
    inbound,
)


class RouterEvaluationTests(IsolatedAsyncioTestCase):
    async def test_records_skips_when_source_or_predicate_misses(self) -> None:
        """Given two unmatched routes; When evaluated; Then explain skips without processors."""
        message = inbound(JsonContent(value={"status": "private-value"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            CompiledRoute("source-miss", ("other-source",), RoutePredicate(), (FailRouting(),), ()),
            CompiledRoute("predicate-miss", (message.source_id,), RoutePredicate(
                json_field=EqualsCondition(path="status", value="private-expected"),
            ), (FailRouting(),), ()),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=8)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(result.intents, ())
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            RouteDecision("source-miss", "source_skip"),
            RouteDecision("predicate-miss", "predicate_skip"),
        ))
        self.assertNotIn("private-", repr(asdict(result.trace)))

    async def test_records_drop_and_fanout_when_routes_process_independently(self) -> None:
        """Given a drop followed by fanout; When evaluated; Then report ordered decisions."""
        message = inbound(TextContent(text="private-body"))
        target = RoutingTarget(
            "target", "client", {"secret": "private-destination"}, frozenset({"text"}),
        )
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route(
                "drop", (KeywordFilter(KeywordOptions(keywords=("absent",))),), (target,),
            ),
            compiled_route("send", (TextPrefix(PrefixOptions(prefix="x")),), (target, target)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=8)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(tuple(item.content for item in result.intents), (
            TextContent(text="xprivate-body"), TextContent(text="xprivate-body"),
        ))
        assert result.trace is not None
        self.assertEqual(result.trace.decisions, (
            ProcessorDecision(1, "drop", "text", route_id="drop"),
            RouteDecision("drop", "drop"),
            ProcessorDecision(1, "keep", "text", "text", route_id="send"),
            RouteDecision("send", "fanout", intent_count=2),
        ))
        self.assertNotIn("private-", repr(asdict(result.trace)))

    async def test_preserves_all_intents_when_shared_budget_ends_inside_pipeline(self) -> None:
        """Given one shared decision slot; When multiple routes run; Then omit, never skip."""
        message = inbound(TextContent(text="body"))
        seen: list[InboundMessage] = []
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route(
                "first", (RememberMessage(seen), RememberMessage(seen)), (target, target),
            ),
            compiled_route("second", (RememberMessage(seen),), (target,)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=1)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(tuple(item.route_id for item in result.intents),
                         ("first", "first", "second"))
        self.assertEqual(len(seen), 3)
        assert result.trace is not None
        self.assertEqual(len(result.trace.decisions), 1)
        self.assertEqual(result.trace.omitted, 4)

    async def test_clamps_budget_when_caller_requests_more_than_the_hard_cap(self) -> None:
        """Given a large trace request; When many routes run; Then retain at most 256 entries."""
        message = inbound(TextContent(text="body"))
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        config = CompiledRoutingConfig(message.route_config_hash, tuple(
            compiled_route(f"route-{index}", (), (target,)) for index in range(300)
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=1_000_000)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(len(result.intents), 300)
        assert result.trace is not None
        self.assertEqual(len(result.trace.decisions), 256)
        self.assertEqual(result.trace.omitted, 44)

    async def test_preserves_route_isolation_when_tracing_mutated_views(self) -> None:
        """Given a mutator and a historical predicate; When evaluated; Then both remain isolated."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        before = message.model_copy(deep=True)
        target = RoutingTarget("target", "client", {}, frozenset({"json"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("mutator", (MutateView(),), (target, target)),
            CompiledRoute("original", (message.source_id,), RoutePredicate(
                json_field=EqualsCondition(path="nested.tags", value=["original"]),
            ), (), (target,)),
        ))

        result = await PureRouter().evaluate(message, config, trace_limit=1)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(message, before)
        self.assertEqual(tuple(item.content for item in result.intents), (
            JsonContent(value={"step": "returned"}), JsonContent(value={"step": "returned"}),
            before.content,
        ))
        content = result.intents[0].content
        assert isinstance(content, JsonContent)
        assert isinstance(content.value, dict)
        content.value["step"] = "consumer-mutation"
        self.assertEqual(result.intents[1].content, JsonContent(value={"step": "returned"}))

    async def test_omits_unsafe_identifiers_when_compiled_routes_bypass_validation(self) -> None:
        """Given unsafe or oversized IDs; When traced; Then retain no raw identifier in trace."""
        message = inbound(TextContent(text="body"))
        for route_id in ("private-url\nhttps://example.test/token", "x" * 129):
            config = CompiledRoutingConfig(message.route_config_hash, (
                compiled_route(route_id, (TextPrefix(PrefixOptions(prefix="x")),)),
            ))
            with self.subTest(route_id=route_id):
                result = await PureRouter().evaluate(message, config, trace_limit=4)

                assert isinstance(result, RoutingReturned)
                assert result.trace is not None
                self.assertEqual(result.trace.decisions, (
                    ProcessorDecision(1, "keep", "text", "text"),
                    RouteDecision(None, "fanout"),
                ))

    async def test_avoids_trace_construction_when_default_router_api_is_used(self) -> None:
        """Given default evaluation; When routes execute; Then trace metadata stays disabled."""
        message = inbound(TextContent(text="body"))
        config = CompiledRoutingConfig(message.route_config_hash, (compiled_route("route"),))
        with patch("relay_engine.processing.router.TraceBuffer", side_effect=AssertionError):
            result = await PureRouter().evaluate(message, config)

        assert isinstance(result, RoutingReturned)
        self.assertEqual(result.intents, ())
        self.assertIsNone(result.trace)
