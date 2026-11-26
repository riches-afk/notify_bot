from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.polling import PollingRepository
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runner_fixture import Reports
from tests.application.source_runtime_fixture import source_configuration
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import polymarket_source


class PolymarketTagCheckpointFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.settings = SqliteSettings(Path(directory) / "tag-checkpoint.db")
        self.server = self.stack.enter_context(https_server())
        self.parsed = source_configuration([polymarket_config()])
        self.policy: DedupPolicy = ExternalIdDedup()
        self.reports = Reports()
        self.now_ms = 600_000

    @asynccontextmanager
    async def session(
        self, exclude_tag_ids: frozenset[str] = frozenset(),
    ) -> AsyncIterator[tuple[PollingRepository[DedupPolicy], PolymarketTop10Source, SourceRunner]]:
        async with (
            open_polling_storage(
                self.settings, routing_retry_policy=RoutingRetryPolicy(),
                delivery_retry_policy=DeliveryRetryPolicy(), clock=lambda: self.now_ms,
            ) as storage,
            polymarket_source(self.server, exclude_tag_ids=exclude_tag_ids) as source,
        ):
            inbox = storage.inbox
            await inbox.persist_snapshot(self.parsed.snapshot)
            runner = SourceRunner(
                source, inbox, PollBinding("top10", self.parsed.snapshot.config_hash, self.policy),
                backlog_soft_limit=10, backlog_hard_limit=20,
                reporter=self.reports, on_committed=lambda: None,
            )
            yield inbox, source, runner
