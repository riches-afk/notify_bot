from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.processing import Router
from relay_engine.contracts.routing import CompiledRoute, CompiledRoutingConfig
from relay_engine.domain.models import DeliveryIntent, JsonContent, TextContent
from relay_engine.domain.processor_options import JsonToTextOptions, KeywordOptions, PrefixOptions
from relay_engine.domain.routing import EqualsCondition, RoutePredicate, RoutingTarget
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing.factories import (
    JSON_TO_TEXT_FACTORY,
    KEYWORD_FILTER_FACTORY,
    TEXT_PREFIX_FACTORY,
)
from relay_engine.processing.router import PureRouter
from tests.unit.processing_fixture import FailRouting, MutateView, compiled_route, inbound


class PureRouterTests(IsolatedAsyncioTestCase):
    async def test_preserves_order_when_multiple_routes_and_targets_match(self) -> None:
        """Given nonalphabetic route/target order; When routing; Then preserve declared order."""
        message = inbound(JsonContent(value={"title": "ready"}))
        target_z = RoutingTarget("z", "client-z", {"channel": "z"}, frozenset({"text"}))
        target_a = RoutingTarget("a", "client-a", {"channel": "a"}, frozenset({"text"}))
        convert = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{title}"))
        prefix = TEXT_PREFIX_FACTORY.create(PrefixOptions(prefix="second: "))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route-z", (convert,), (target_z, target_a)),
            compiled_route("route-a", (convert, prefix), (target_a,)),
        ))
        router: Router[CompiledRoutingConfig] = PureRouter()

        intents = await router.route(message, config)

        self.assertEqual(intents, (
            DeliveryIntent(route_id="route-z", target_id="z", client_id="client-z",
                           destination={"channel": "z"}, content=TextContent(text="ready")),
            DeliveryIntent(route_id="route-z", target_id="a", client_id="client-a",
                           destination={"channel": "a"}, content=TextContent(text="ready")),
            DeliveryIntent(route_id="route-a", target_id="a", client_id="client-a",
                           destination={"channel": "a"}, content=TextContent(text="second: ready")),
        ))

    async def test_skips_processors_when_source_or_predicate_does_not_match(self) -> None:
        """Given failures behind unmatched source/when conditions; When routing; Then skip them."""
        message = inbound(JsonContent(value={"status": "other"}))
        target = RoutingTarget("target", "client", {}, frozenset({"json"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            CompiledRoute("source-miss", ("another-source",), RoutePredicate(),
                          (FailRouting(),), (target,)),
            CompiledRoute("predicate-miss", (message.source_id,),
                          RoutePredicate(json_field=EqualsCondition(path="status", value="ready")),
                          (FailRouting(),), (target,)),
        ))

        intents = await PureRouter().route(message, config)

        self.assertEqual(intents, ())

    async def test_returns_no_intents_when_no_routes_are_configured(self) -> None:
        """Given an empty snapshot; When routing; Then return a successful empty decision."""
        message = inbound(TextContent(text="body"))

        config = CompiledRoutingConfig(message.route_config_hash, ())

        intents = await PureRouter().route(message, config)

        self.assertEqual(intents, ())

    async def test_continues_other_routes_when_one_route_filters_message(self) -> None:
        """Given a filtered first route; When routing; Then later routes still start original."""
        message = inbound(TextContent(text="body"))
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        reject = KEYWORD_FILTER_FACTORY.create(KeywordOptions(keywords=("absent",)))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("filtered", (reject, FailRouting()), (target,)),
            compiled_route("accepted", (), (target,)),
        ))

        intents = await PureRouter().route(message, config)

        self.assertEqual(tuple((item.route_id, item.content) for item in intents),
                         (("accepted", TextContent(text="body")),))

    async def test_keeps_duplicate_destination_when_separate_routes_share_target(self) -> None:
        """Given one target in two routes; When routing; Then preserve both deliveries."""
        message = inbound(TextContent(text="body"))
        target = RoutingTarget("shared", "client", {"room": {"id": "same"}}, frozenset({"text"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("first", (), (target,)), compiled_route("second", (), (target,)),
        ))

        intents = await PureRouter().route(message, config)

        self.assertEqual(tuple((item.route_id, item.target_id) for item in intents),
                         (("first", "shared"), ("second", "shared")))

    async def test_isolates_routes_when_earlier_plugin_mutates_nested_view(self) -> None:
        """Given a mutating route; When evaluating later predicates; Then use pristine JSON."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        before = message.model_copy(deep=True)
        target = RoutingTarget("target", "client", {}, frozenset({"json"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("mutator", (MutateView(),), (target,)),
            CompiledRoute("original", (message.source_id,), RoutePredicate(
                json_field=EqualsCondition(path="nested.tags", value=["original"])
            ), (), (target,)),
        ))

        intents = await PureRouter().route(message, config)

        self.assertEqual(tuple(item.route_id for item in intents), ("mutator", "original"))
        self.assertEqual(intents[0].content, JsonContent(value={"step": "returned"}))
        self.assertEqual(intents[1].content, before.content)
        self.assertEqual(message, before)

    async def test_aborts_whole_computation_when_later_route_raises_typed_error(self) -> None:
        """Given a successful route; When a later one fails; Then return no partial tuple."""
        message = inbound(TextContent(text="body"))
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("success", (), (target,)),
            compiled_route("failure", (FailRouting(),), (target,)),
        ))

        with self.assertRaises(RoutingError) as raised:
            await PureRouter().route(message, config)

        self.assertEqual(raised.exception.code, "processor_failed")

    async def test_rejects_snapshot_when_config_hash_does_not_match_event(self) -> None:
        """Given the wrong snapshot hash; When routing; Then reject before invoking any plugin."""
        message = inbound(TextContent(text="body"))
        config = CompiledRoutingConfig("b" * 64, (compiled_route("failure", (FailRouting(),)),))

        with self.assertRaises(RoutingError) as raised:
            await PureRouter().route(message, config)

        self.assertEqual(raised.exception.code, "snapshot_incompatible")

    async def test_repeats_deterministically_when_same_event_and_snapshot_are_routed(self) -> None:
        """Given a mutating plugin and fixed event; When replaying; Then decisions agree."""
        message = inbound(JsonContent(value={"nested": {"tags": ["original"]}}))
        target = RoutingTarget(
            "target", "client", {"room": {"id": "original"}}, frozenset({"json"}),
        )
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route", (MutateView(),), (target,)),
        ))
        router = PureRouter()
        expected = await router.route(message, config)

        replayed = await router.route(message, config)

        self.assertEqual(replayed, expected)

    async def test_owns_intents_when_consumer_mutates_one_target_result(self) -> None:
        """Given shared JSON content/targets; When mutating one intent; Then siblings survive."""
        message = inbound(JsonContent(value={"status": "original"}))
        target = RoutingTarget(
            "target", "client", {"room": {"id": "original"}}, frozenset({"json"}),
        )
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("first", (), (target,)), compiled_route("second", (), (target,)),
        ))
        intents = await PureRouter().route(message, config)
        content = intents[0].content
        destination = intents[0].destination["room"]
        assert isinstance(content, JsonContent)
        assert isinstance(content.value, dict)
        assert isinstance(destination, dict)

        content.value["status"] = "mutated"
        destination["id"] = "mutated"

        self.assertEqual(intents[1].content, JsonContent(value={"status": "original"}))
        self.assertEqual(intents[1].destination, {"room": {"id": "original"}})
        self.assertEqual(target.destination, {"room": {"id": "original"}})
        self.assertEqual(message.content, JsonContent(value={"status": "original"}))

    async def test_rejects_output_when_target_accepts_only_original_kind(self) -> None:
        # Given a JSON-only target and a pipeline that converts JSON into text.
        message = inbound(JsonContent(value={"title": "ready"}))
        target = RoutingTarget("target", "client", {}, frozenset({"json"}))
        convert = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{title}"))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route", (convert,), (target,)),
        ))

        # When the actual pipeline output is incompatible with the selected target.
        with self.assertRaises(RoutingError) as raised:
            await PureRouter().route(message, config)

        # Then report target incompatibility rather than accepting the original input kind.
        self.assertEqual(raised.exception.code, "plugin_incompatible")

    async def test_routes_converted_text_when_target_accepts_only_text(self) -> None:
        # Given JSON input and a text-only target after JSON-to-text conversion.
        message = inbound(JsonContent(value={"title": "ready"}))
        target = RoutingTarget("target", "client", {}, frozenset({"text"}))
        convert = JSON_TO_TEXT_FACTORY.create(JsonToTextOptions(template="{title}"))
        config = CompiledRoutingConfig(message.route_config_hash, (
            compiled_route("route", (convert,), (target,)),
        ))

        # When the router checks the converted content rather than the original JSON.
        intents = await PureRouter().route(message, config)

        # Then the supported post-pipeline text produces the intended delivery.
        self.assertEqual(intents, (DeliveryIntent(
            route_id="route", target_id="target", client_id="client", destination={},
            content=TextContent(text="ready"),
        ),))
