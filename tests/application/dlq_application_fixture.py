import asyncio
import os
import sqlite3
import sys
import threading
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

import yaml

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing import open_routing
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.dlq import RequeueResult
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonContent,
    JsonValue,
    SendResult,
    SourceBatch,
    SourceEvent,
)
from relay_engine.domain.repository import BatchCommit, ClaimQuery
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import ClientConfig, TargetConfig
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_dlq import open_dlq_reader
from tests.clients.apprise_fixture import LoopbackServer
from tests.unit.config_fixture import MINIMAL

ROOT = Path(__file__).resolve().parents[2]


@dataclass(slots=True)
class PreflightClient:
    secrets: SecretProvider
    validated: list[str] = field(default_factory=list)
    closed: bool = False
    capabilities: ClientCapabilities = field(default_factory=ClientCapabilities)
    execution_policy: ClientExecutionPolicy = ClientExecutionPolicy(15, 2)

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        name = destination["url_env"]
        assert isinstance(name, str)
        try:
            self.secrets.get(name)
        except ConfigurationError:
            raise SendError("permanent", code="secret_missing") from None
        self.validated.append(name)

    async def send(self, request: DeliveryRequest) -> SendResult:
        raise AssertionError("requeue must not send")

    async def aclose(self) -> None:
        self.closed = True


@dataclass(frozen=True, slots=True)
class PreflightFactory:
    client: PreflightClient
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[AppriseOptions] = AppriseOptions
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> PreflightClient:
        return self.client


class DlqApplicationFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "dlq.db"
        self.config_path = Path(directory) / "relay.yaml"
        self.settings = SqliteSettings(self.path)
        self.now = 1_700_000_000_000
        parsed = parse_configuration(MINIMAL, builtin_registry(), {
            "TELEGRAM_APPRISE_URL": "synthetic", "A_URL": "synthetic", "B_URL": "synthetic",
        })
        historic = parsed.config.model_copy(update={"targets": (
            TargetConfig(id="A", client_id="notices", destination={"url_env": "A_URL"}),
            TargetConfig(id="B", client_id="notices", destination={"url_env": "B_URL"}),
        ), "routes": (parsed.config.routes[0].model_copy(update={"target_ids": ("A", "B")}),)})
        raw = historic.model_dump(mode="json")
        parsed = parse_configuration(yaml.safe_dump(raw), builtin_registry(), {
            "A_URL": "synthetic", "B_URL": "synthetic",
        })
        self.snapshot = parsed.snapshot
        self.config = historic.model_copy(update={
            "storage": historic.storage.model_copy(update={"sqlite_path": str(self.path)}),
            "sources": (historic.sources[0].model_copy(update={
                "plugin": "unknown_source", "options": {"auth": "${ENV:SOURCE_UNSET}"},
            }),),
            "clients": (*historic.clients, ClientConfig(
                id="unrelated", plugin="unknown_client", options={"unknown": "synthetic-secret"},
            )),
            "targets": (*historic.targets, TargetConfig(
                id="unrelated", client_id="unrelated", destination={"url_env": "UNSET"},
            )),
            "routes": (historic.routes[0].model_copy(update={"processors": ()}),),
        })
        self.write_config()
        session = await self.stack.enter_async_context(open_routing(
            self.settings, retry_policy=RoutingRetryPolicy(max_attempts=1),
            registry=processor_registry(discover=False), clock=lambda: self.now,
        ))
        self.routing = session
        await session.repository.persist_snapshot(self.snapshot)
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            "feed", SourceBatch(events=(
                SourceEvent(external_id="normal", content=JsonContent(
                    value={"title": "synthetic-secret"},
                )), SourceEvent(external_id="poison", content=JsonContent(value={})),
            )), self.snapshot.config_hash, ExternalIdDedup(),
        )
        await session.repository.commit_batch(commit)
        await session.worker.run_once()
        self.delivery = await self.stack.enter_async_context(open_delivery_inbox(
            self.settings, clock=lambda: self.now, jitter=lambda: 1.0,
        ))
        claims = await self.delivery.claim_due(ClaimQuery(self.now, 120_000, 10))
        self.succeeded = next(claim for claim in claims if claim.request.target_id == "A")
        failed = next(claim for claim in claims if claim.request.target_id == "B")
        self.failed_id = failed.request.delivery_id
        await self.delivery.finish_success(self.succeeded, SendResult(remote_message_id="private"))
        await self.delivery.finish_failure(failed, SendError("unknown", code="send_timeout"))
        for _ in range(5):
            self.now += 100_000
            failed, = await self.delivery.claim_due(ClaimQuery(self.now, 120_000, 10))
            await self.delivery.finish_failure(failed, SendError("unknown", code="send_timeout"))
        async with open_dlq_reader(self.settings) as reader:
            letters = await reader.list_dead_letters(limit=50)
        self.delivery_id = next(letter.id for letter in letters if letter.origin_kind == "delivery")
        self.routing_id = next(letter.id for letter in letters if letter.origin_kind == "routing")
        self.secrets = SecretResolver({"B_URL": "synthetic"})
        self.client = PreflightClient(self.secrets)
        self.registry = self.make_registry()

    def make_registry(self, *, processors: bool = True) -> Registry:
        registry = (processor_registry(discover=False, include_client_schemas=False)
                    if processors else builtin_registry(
                        include_processor_schemas=False, include_client_schemas=False,
                    ))
        registry.register("clients", "apprise", PreflightFactory(self.client))
        return registry

    def write_config(self) -> None:
        self.config_path.write_text(
            yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8",
        )

    async def requeue(self, identity: str) -> RequeueResult:
        from relay_engine.application.dlq import requeue_dead_letter

        return await requeue_dead_letter(
            self.config_path, identity, secrets=self.secrets, registry=self.registry,
        )

    def state(self) -> tuple[tuple[tuple[str | int | None, ...], ...], ...]:
        return tuple(self.rows(f"SELECT * FROM {table}") for table in (
            "incoming_events", "deliveries", "delivery_attempts", "dead_letters",
        ))

    def rows(self, statement: str) -> tuple[tuple[str | int | None, ...], ...]:
        with closing(sqlite3.connect(self.path)) as connection:
            rows: list[tuple[str | int | None, ...]] = connection.execute(statement).fetchall()
            return tuple(rows)

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)

    async def invoke(
        self, arguments: tuple[str, ...], *, environment: dict[str, str] | None = None,
        blocked: bool = False,
    ) -> tuple[int, str, str]:
        launch = ("-c", "import sys; sys.modules['apprise'] = None; "
                  "from unittest.mock import patch; "
                  "from relay_engine.cli import main; "
                  "from relay_engine.infrastructure.registry import Registry; "
                  "from relay_engine.infrastructure.secrets import SecretResolver; "
                  "guard=patch.object(Registry, 'discover', "
                  "side_effect=AssertionError('discovery')); "
                  "secret=patch.object(SecretResolver, 'get', "
                  "side_effect=AssertionError('secret')); "
                  "guard.start(); secret.start(); raise SystemExit(main(sys.argv[1:]))")
        process = await asyncio.create_subprocess_exec(
            sys.executable, *(launch if blocked else ("-m", "relay_engine")), *arguments,
            cwd=ROOT, env={**{key: value for key, value in os.environ.items()
                             if key not in {"A_URL", "B_URL", "SOURCE_UNSET", "UNSET"}},
                           "PYTHONPATH": str(ROOT / "src"),
                           **({} if environment is None else environment)},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        async with asyncio.timeout(10):
            stdout, stderr = await process.communicate()
        assert process.returncode is not None
        return process.returncode, stdout.decode(), stderr.decode()

    async def start_server(self) -> LoopbackServer:
        server = LoopbackServer()
        thread = threading.Thread(target=partial(server.serve_forever, poll_interval=0.01))
        thread.start()

        async def close() -> None:
            server.release.set()
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join()

        self.stack.push_async_callback(close)
        return server
