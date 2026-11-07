import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.client_runtime import ClientRuntime, open_client_runtime
from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.application.routing import open_routing
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, RoutingSnapshot
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonValue,
    SendResult,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox


@dataclass(slots=True)
class DispatchClient:
    execution_policy: ClientExecutionPolicy = ClientExecutionPolicy(15, 2)
    capabilities: ClientCapabilities = field(default_factory=ClientCapabilities)
    sent: list[DeliveryRequest] = field(default_factory=list)
    requests: asyncio.Queue[DeliveryRequest] = field(default_factory=asyncio.Queue)
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    gate: asyncio.Event | None = None
    validation_error: SendError | RuntimeError | None = None
    destinations: list[dict[str, JsonValue]] = field(default_factory=list)
    send_error: SendError | RuntimeError | TimeoutError | None = None
    active: int = 0
    peak: int = 0
    closed: bool = False

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        self.destinations.append(destination.copy())
        if self.validation_error is not None:
            raise self.validation_error

    async def send(self, request: DeliveryRequest) -> SendResult:
        self.sent.append(request)
        self.requests.put_nowait(request)
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.entered.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.send_error is not None:
                raise self.send_error
            return SendResult(remote_message_id=request.delivery_id)
        finally:
            self.active -= 1

    async def aclose(self) -> None:
        self.closed = True


@dataclass(slots=True)
class DispatchFactory:
    clients: list[DispatchClient] = field(default_factory=list)
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[AppriseOptions] = AppriseOptions
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> DispatchClient:
        client = DispatchClient(
            ClientExecutionPolicy(config.timeout_seconds, config.max_concurrency),
        )
        self.clients.append(client)
        return client


@dataclass(frozen=True, slots=True)
class UnusedSecrets:
    def get(self, name: str) -> str:
        raise AssertionError("fake clients must not resolve source or destination secrets")


def dispatch_config() -> RelayConfig:
    return RelayConfig.model_validate({
        "schema_version": 1,
        "sources": [{"id": "feed", "plugin": "unavailable_source", "options": {
            "authorization": "${ENV:UNAVAILABLE_SOURCE_AUTH}",
        }}],
        "clients": [{"id": "alpha", "plugin": "fake"}, {"id": "beta", "plugin": "fake"}],
        "targets": [
            {"id": "first", "client_id": "alpha", "destination": {"url_env": "FIRST_URL"}},
            {"id": "second", "client_id": "beta", "destination": {"url_env": "SECOND_URL"}},
        ],
        "routes": [{"id": "route", "source_ids": ["feed"], "target_ids": ["first", "second"]}],
    })


def dispatch_snapshot(config: RelayConfig) -> RoutingSnapshot:
    rules = json.dumps(routing_snapshot_payload(config).model_dump(mode="json"),
                       sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return RoutingSnapshot(sha256(rules.encode()).hexdigest(), rules)


async def turn() -> None:
    ready = asyncio.Event()
    asyncio.get_running_loop().call_soon(ready.set)
    await ready.wait()


class DispatcherFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "dispatch.db"
        self.settings = SqliteSettings(self.path)
        self.config = dispatch_config()
        self.snapshot = dispatch_snapshot(self.config)
        self.factory = DispatchFactory()
        self.registry = Registry()
        self.registry.register("clients", "fake", self.factory)
        self.now = 1_800_000_000_000
        self.monotime = 0.0
        self.sequence = 0

    async def seed(self, count: int = 1) -> None:
        async with open_routing(
            self.settings, registry=self.registry, clock=lambda: self.now,
        ) as scope:
            await scope.repository.persist_snapshot(self.snapshot)
            events = tuple(SourceEvent(external_id=f"event-{self.sequence + index}",
                content=TextContent(text="synthetic")) for index in range(count))
            self.sequence += count
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=events), self.snapshot.config_hash, ExternalIdDedup(),
            )
            await scope.repository.commit_batch(commit)
            await scope.worker.run_once(1000)

    async def resources(
        self, settings: DispatchSettings | None = None,
    ) -> tuple[DeliveryRepository, ClientRuntime]:
        runtime = await self.stack.enter_async_context(open_client_runtime(
            self.config, secrets=UnusedSecrets(), registry=self.registry, settings=settings,
        ))
        repository = await self.stack.enter_async_context(open_delivery_inbox(
            self.settings, clock=lambda: self.now, jitter=lambda: 1.0,
        ))
        return repository, runtime

    def dispatcher(
        self, repository: DeliveryRepository, runtime: ClientRuntime,
    ) -> DeliveryDispatcher:
        dispatcher = DeliveryDispatcher(
            repository, runtime, clock=lambda: self.now, monotonic=lambda: self.monotime,
        )
        self.stack.push_async_callback(dispatcher.aclose)
        return dispatcher

    def scalar(self, statement: str) -> str | int | None:
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(statement).fetchone()
            assert row is not None
            result: str | int | None = row[0]
            return result

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)
