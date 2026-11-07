from unittest import IsolatedAsyncioTestCase

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import JsonContent, TextContent
from relay_engine.domain.routing import EqualsCondition, ExistsCondition, InCondition
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import (
    JsonFieldCondition,
    ProcessorConfig,
    RouteCondition,
)
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.processing.factories import JSON_TO_TEXT_FACTORY
from relay_engine.processing.router import PureRouter
from tests.application.routing_fixture import (
    historic_payload,
    historic_snapshot,
    message,
    snapshot_from,
)
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class RoutingCompilerTests(IsolatedAsyncioTestCase):
    async def test_checks_actual_input_when_snapshot_has_no_source_output_metadata(self) -> None:
        # Given no source-kind metadata and a text processor without a when restriction.
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={
            "when": RouteCondition(), "processors": (ProcessorConfig(
                plugin="text_prefix", options={"prefix": "old "},
            ),),
        })
        snapshot = snapshot_from(payload.model_copy(update={"routes": (route,)}))

        # When compiling and routing the actual text event without current source settings.
        compiled = RoutingCompiler(processor_registry(discover=False)).compile(snapshot)
        intents = await PureRouter().route(message(TextContent(text="body"), snapshot), compiled)

        # Then the actual input is accepted rather than falsely assuming JSON source output.
        self.assertEqual(intents[0].content, TextContent(text="old body"))

    async def test_preserves_order_when_historic_routes_and_chains_are_compiled(self) -> None:
        # Given ordered transformations, reordered targets, and a second independent route.
        payload = historic_payload()
        second = payload.targets[0].model_copy(update={"id": "second"})
        route = payload.routes[0].model_copy(update={
            "target_ids": ("second", "alerts"),
            "processors": (*payload.routes[0].processors,
                           ProcessorConfig(plugin="text_prefix", options={"prefix": "A"}),
                           ProcessorConfig(plugin="text_prefix", options={"prefix": "B"})),
        })
        later = payload.routes[0].model_copy(update={"id": "later"})
        snapshot = snapshot_from(payload.model_copy(update={
            "targets": (*payload.targets, second), "routes": (route, later),
        }))

        # When historic compilation feeds the pure router.
        compiled = RoutingCompiler(processor_registry(discover=False)).compile(snapshot)
        intents = await PureRouter().route(
            message(JsonContent(value={"title": "x"}), snapshot), compiled
        )

        # Then route, processor, and target order all remain observable in the fan-out.
        self.assertEqual(tuple((intent.route_id, intent.target_id) for intent in intents), (
            ("route", "second"), ("route", "alerts"), ("later", "alerts"),
        ))
        self.assertEqual(tuple(intent.content for intent in intents), (
            TextContent(text="BAx"), TextContent(text="BAx"), TextContent(text="x"),
        ))

    async def test_routes_historic_bytes_when_current_configuration_has_changed(self) -> None:
        """Given historic bytes and different YAML; When routing; Then use historic rules."""
        registry = processor_registry(discover=False)
        current = parse_configuration(
            MINIMAL.replace('"{title}"', '"new {title}"').replace(
                "TELEGRAM_APPRISE_URL", "FEISHU_APPRISE_URL"
            ), registry, ENVIRONMENT,
        )
        self.assertNotEqual(current.snapshot.config_hash, historic_snapshot().config_hash)
        compiler = RoutingCompiler(registry)

        compiled = compiler.compile(historic_snapshot())
        intents = await PureRouter().route(message(JsonContent(value={"title": "old"})), compiled)

        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0].content, TextContent(text="old"))
        self.assertEqual(intents[0].client_id, "notices")
        self.assertEqual(intents[0].destination, {"url_env": "TELEGRAM_APPRISE_URL"})

    def test_preserves_operand_presence_when_compiling_historic_conditions(self) -> None:
        """Given all operand forms; When compiling; Then null remains distinct from absent."""
        compiler = RoutingCompiler(processor_registry(discover=False))
        fixtures = (
            (JsonFieldCondition(path="status", operator="exists"), ExistsCondition("status")),
            (JsonFieldCondition(path="status", operator="equals", value=None),
             EqualsCondition("status", None)),
            (JsonFieldCondition(path="status", operator="equals", value={"codes": [1, False]}),
             EqualsCondition("status", {"codes": [1, False]})),
            (JsonFieldCondition(path="status", operator="in", values=(None, "ready")),
             InCondition("status", (None, "ready"))),
        )
        for condition, expected in fixtures:
            payload = historic_payload()
            route = payload.routes[0].model_copy(update={
                "when": RouteCondition(json_field=condition),
            })

            compiled = compiler.compile(
                snapshot_from(payload.model_copy(update={"routes": (route,)}))
            )

            self.assertEqual(compiled.routes[0].predicate.json_field, expected)

    def test_skips_disabled_routes_when_their_processor_is_unavailable(self) -> None:
        """Given a disabled route with an absent processor; When compiling; Then skip it."""
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={
            "enabled": False, "processors": (ProcessorConfig(plugin="uninstalled"),),
        })

        compiled = RoutingCompiler(processor_registry(discover=False)).compile(
            snapshot_from(payload.model_copy(update={"routes": (route,)}))
        )

        self.assertEqual(compiled.routes, ())

    def test_recovers_when_missing_plugin_is_registered_after_failed_compile(self) -> None:
        """Given a missing factory; When registered later; Then compilation recovers."""
        registry = builtin_registry(include_processor_schemas=False)
        compiler = RoutingCompiler(registry)
        with self.assertRaises(RoutingError) as failure:
            compiler.compile(historic_snapshot())
        self.assertEqual(failure.exception.code, "plugin_missing")
        registry.register("processors", "json_to_text", JSON_TO_TEXT_FACTORY)

        compiled = compiler.compile(historic_snapshot())

        self.assertEqual(len(compiled.routes[0].processors), 1)
        self.assertIs(compiler.compile(historic_snapshot()), compiled)

    def test_rejects_schema_only_processor_when_factory_is_unavailable(self) -> None:
        """Given a schema-only registry; When compiling; Then report missing execution plugin."""
        compiler = RoutingCompiler(builtin_registry())

        with self.assertRaises(RoutingError) as failure:
            compiler.compile(historic_snapshot())

        self.assertEqual(failure.exception.code, "plugin_missing")

    def test_revalidates_envelope_when_forged_bytes_reuse_a_cached_hash(self) -> None:
        """Given a successful cache entry; When bytes differ under its hash; Then reject them."""
        compiler = RoutingCompiler(processor_registry(discover=False))
        snapshot = historic_snapshot()
        compiler.compile(snapshot)
        forged = RoutingSnapshot(
            snapshot.config_hash, snapshot.rules_json.replace("{title}", "evil")
        )

        with self.assertRaises(RoutingError) as failure:
            compiler.compile(forged)

        self.assertEqual(failure.exception.code, "snapshot_incompatible")
