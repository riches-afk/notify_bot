from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import ContentKind, JsonContent, SourceEvent, TextContent
from relay_engine.infrastructure.config_schema import RouteCondition, TargetConfig
from relay_engine.infrastructure.plugin_metadata import PluginLocation, PluginMetadata
from relay_engine.infrastructure.plugin_schemas import AppriseOptions
from relay_engine.infrastructure.registry import Registry, SchemaDescriptor
from relay_engine.infrastructure.routing_snapshot import RoutingClientIdentity
from tests.application.routing_fixture import historic_payload, snapshot_from
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture


def register_client(registry: Registry, name: str, kinds: frozenset[ContentKind]) -> None:
    registry.register_schema(SchemaDescriptor(
        PluginLocation("clients", name),
        PluginMetadata(1, "test", AppriseOptions, ClientPluginCapabilities(kinds)),
    ))


def passthrough_snapshot(plugins: tuple[str, ...]) -> RoutingSnapshot:
    """Freeze routes under earlier JSON-capable metadata, without current source settings."""
    earlier_registry = Registry()
    for plugin in plugins:
        register_client(earlier_registry, plugin, frozenset({"json", "text"}))
    payload = historic_payload()
    clients = tuple(RoutingClientIdentity(id=plugin, plugin=plugin) for plugin in plugins)
    targets = tuple(TargetConfig(
        id=f"target-{index}", client_id=plugin, destination={"url_env": "TEST_DESTINATION"},
    ) for index, plugin in enumerate(plugins))
    route = payload.routes[0].model_copy(update={
        "when": RouteCondition(), "processors": (),
        "target_ids": tuple(target.id for target in targets),
    })
    snapshot = snapshot_from(payload.model_copy(update={
        "clients": clients, "targets": targets, "routes": (route,),
    }))
    RoutingCompiler(earlier_registry).compile(snapshot)
    return snapshot


class RoutingClientCapabilityTests(RoutingSqliteFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        register_client(self.registry, "json_client", frozenset({"json"}))
        register_client(self.registry, "changed_client", frozenset({"text"}))

    def assert_capability_retry(self) -> None:
        state = self.scalar(
            "SELECT json_object('status', status, 'route_attempts', route_attempts, "
            "'last_error_code', last_error_code) FROM incoming_events"
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM deliveries"), 0,
            f"SQL event state: {state}",
        )
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 1)
        self.assertEqual(self.scalar(
            "SELECT last_error_code FROM incoming_events"
        ), "plugin_incompatible")

    async def test_routes_json_when_passthrough_client_accepts_json(self) -> None:
        # Given a frozen unrestricted route with no processors and a JSON-capable client.
        await self.ingest((SourceEvent(
            external_id="json", content=JsonContent(value={"title": "unchanged"}),
        ),), passthrough_snapshot(("json_client",)))

        # When the real worker routes the persisted JSON event.
        examined = await self.worker.run_once()

        # Then passthrough preserves JSON and completes without a routing failure.
        self.assertEqual(examined, 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar(
            "SELECT json_extract(content_json, '$.kind') FROM deliveries"
        ), "json")
        self.assertEqual(self.scalar(
            "SELECT json_extract(content_json, '$.value.title') FROM deliveries"
        ), "unchanged")

    async def test_retries_event_when_passthrough_json_is_unsupported(self) -> None:
        # Given the same historic plugin identity now accepts text only, with no when/processors.
        await self.ingest((SourceEvent(
            external_id="json", content=JsonContent(value={"title": "unsupported"}),
        ),), passthrough_snapshot(("changed_client",)))

        # When the real worker evaluates actual JSON under the current client metadata.
        await self.worker.run_once()

        # Then no delivery is durable and exactly one classified routing failure is recorded.
        self.assert_capability_retry()

    async def test_routes_text_when_passthrough_client_accepts_text(self) -> None:
        # Given an unrestricted historic route and a client that now accepts text only.
        await self.ingest((SourceEvent(
            external_id="text", content=TextContent(text="unchanged"),
        ),), passthrough_snapshot(("changed_client",)))

        # When the real worker routes a supported text event through the same passthrough.
        examined = await self.worker.run_once()

        # Then supported text remains deliverable without inventing source-kind restrictions.
        self.assertEqual(examined, 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar(
            "SELECT json_extract(content_json, '$.text') FROM deliveries"
        ), "unchanged")

    async def test_discards_all_intents_when_later_target_rejects_json(self) -> None:
        # Given ordered targets accepting JSON first and text only second, without processors.
        await self.ingest((SourceEvent(
            external_id="mixed", content=JsonContent(value={"title": "all or nothing"}),
        ),), passthrough_snapshot(("json_client", "changed_client")))

        # When the real worker evaluates the later incompatible target.
        await self.worker.run_once()

        # Then even the earlier supported target has no delivery and the whole event retries.
        self.assert_capability_retry()
