import asyncio
import json
import logging
from dataclasses import dataclass, field
from hashlib import sha256
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonValue,
    SendResult,
    TextContent,
)
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload


def runtime_config() -> RelayConfig:
    return RelayConfig.model_validate({
        "schema_version": 1,
        "sources": [{"id": "feed", "plugin": "unavailable_source", "options": {
            "authorization": "${ENV:UNAVAILABLE_SOURCE_AUTH}",
        }}],
        "clients": [
            {"id": "first", "plugin": "recording"},
            {"id": "second", "plugin": "recording"},
        ],
        "targets": [
            {"id": "alerts", "client_id": "first", "destination": {"url_env": "FIRST_URL"}},
            {"id": "other", "client_id": "second", "destination": {"url_env": "MISSING_URL"}},
        ],
        "routes": [{"id": "route", "source_ids": ["feed"], "target_ids": ["alerts"]}],
    })


def candidate_and_snapshot(config: RelayConfig) -> tuple[DeliveryCandidate, RoutingSnapshot]:
    payload = routing_snapshot_payload(config).model_dump(mode="json")
    rules = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    snapshot = RoutingSnapshot(sha256(rules.encode("utf-8")).hexdigest(), rules)
    candidate = DeliveryCandidate(DeliveryRequest(
        delivery_id="delivery", event_id="event", route_id="route", target_id="alerts",
        destination={key: value for key, value in config.targets[0].destination.items()},
        content=TextContent(text="synthetic"),
    ), "first", snapshot.config_hash)
    return candidate, snapshot


@dataclass(slots=True)
class RecordingSecrets:
    values: dict[str, str] = field(default_factory=dict)
    lookups: list[str] = field(default_factory=list)

    def get(self, name: str) -> str:
        self.lookups.append(name)
        if name not in self.values:
            raise AssertionError("unexpected secret resolution")
        return self.values[name]


@dataclass(slots=True)
class RecordingClient:
    name: str
    events: list[str]
    execution_policy: ClientExecutionPolicy = ClientExecutionPolicy(15, 2)
    capabilities: ClientCapabilities = field(default_factory=ClientCapabilities)
    validations: list[dict[str, JsonValue]] = field(default_factory=list)
    close_started: asyncio.Event = field(default_factory=asyncio.Event)
    close_gate: asyncio.Event | None = None
    close_error: RuntimeError | asyncio.CancelledError | None = None

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        self.validations.append(destination.copy())

    async def send(self, request: DeliveryRequest) -> SendResult:
        raise AssertionError("runtime must not send")

    async def aclose(self) -> None:
        self.events.append(f"client:{self.name}")
        self.close_started.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.close_error is not None:
            raise self.close_error


@dataclass(slots=True)
class RecordingFactory:
    events: list[str] = field(default_factory=list)
    clients: list[RecordingClient] = field(default_factory=list)
    failure_at: int | None = None
    failure: LookupError = field(default_factory=lambda: LookupError("factory defect"))
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[AppriseOptions] = AppriseOptions
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> RecordingClient:
        if len(self.clients) == self.failure_at:
            raise self.failure
        client = RecordingClient(
            str(len(self.clients)), self.events,
            ClientExecutionPolicy(config.timeout_seconds, config.max_concurrency),
        )
        self.clients.append(client)
        return client


class ObservedRunner(ExecutorBlockingSendRunner):
    def __init__(self, concurrency: int, events: list[str]) -> None:
        super().__init__(concurrency)
        self.concurrency = concurrency
        self.events = events
        self.close_started = asyncio.Event()

    async def aclose(self) -> None:
        self.events.append("runner:close")
        self.close_started.set()
        await super().aclose()
        self.events.append("runner:closed")


async def turn() -> None:
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    loop.call_soon(ready.set_result, None)
    await ready


class ClientRuntimeFixture(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.config = runtime_config()
        self.secrets = RecordingSecrets()
        self.factory = RecordingFactory()
        self.registry = Registry()
        self.registry.register("clients", "recording", self.factory)
        self.runners: list[ObservedRunner] = []
        self.filters = tuple(logging.getLogger("apprise").filters)

        def runner(concurrency: int) -> ObservedRunner:
            instance = ObservedRunner(concurrency, self.factory.events)
            self.runners.append(instance)
            return instance

        replacement = patch(
            "relay_engine.application.client_runtime.ExecutorBlockingSendRunner", new=runner,
        )
        replacement.start()
        self.addCleanup(replacement.stop)
        discovery = patch.object(
            self.registry, "discover", side_effect=AssertionError("unexpected plugin discovery"),
        )
        discovery.start()
        self.addCleanup(discovery.stop)

    def assert_released(self, clients: tuple[str, ...]) -> None:
        self.assertEqual(self.factory.events, [
            *(f"client:{name}" for name in clients), "runner:close", "runner:closed",
        ])
        self.assertEqual(tuple(logging.getLogger("apprise").filters), self.filters)

    async def assert_draining(self, closing: asyncio.Task[bool | None]) -> None:
        for attempt in range(3):
            closing.cancel(f"cleanup cancellation {attempt}")
            await turn()
            self.assertFalse(closing.done())
            self.assertNotEqual(tuple(logging.getLogger("apprise").filters), self.filters)


def cold_import_probe() -> None:
    import sys

    from relay_engine.application.client_runtime import open_client_runtime
    from relay_engine.infrastructure.client_instantiation import instantiate_client

    registry = Registry()
    factory = RecordingFactory()
    registry.register("clients", "recording", factory)

    async def probe() -> None:
        async with open_client_runtime(
            runtime_config(), secrets=RecordingSecrets(), registry=registry,
        ) as runtime:
            assert runtime.registry is registry
            assert tuple(runtime.clients) == ("first", "second")

    assert callable(instantiate_client)
    asyncio.run(probe())
    assert "relay_engine.application.client_registry" not in sys.modules


class ClientRuntimeApiProbe(IsolatedAsyncioTestCase):
    async def test_sends_synthetic_message_when_relevant_subset_is_opened(self) -> None:
        """Given a fake transport; When using the public scope; Then bind and send without I/O."""
        from relay_engine.application.client_runtime import open_client_runtime
        from tests.unit.client_execution_fixture import FakeClientFactory

        config = runtime_config()
        config.targets[0].destination["url_env"] = "TEST_DESTINATION"
        registry = Registry()
        registry.register("clients", "recording", FakeClientFactory())
        secrets = RecordingSecrets()
        candidate, snapshot = candidate_and_snapshot(config)
        filters = tuple(logging.getLogger("apprise").filters)

        async with open_client_runtime(
            config, secrets=secrets, registry=registry, client_ids=("first",),
        ) as runtime:
            client = await runtime.bindings.validate_candidate(candidate, snapshot)
            result = await client.send(candidate.request)

        self.assertEqual(result.remote_message_id, "delivery")
        self.assertEqual(secrets.lookups, [])
        self.assertEqual(tuple(logging.getLogger("apprise").filters), filters)
