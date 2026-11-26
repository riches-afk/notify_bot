from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.source_runner import SourceRunner
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import SourceBatch, TextContent
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config_schema import DedupConfig
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runner_fixture import Reports
from tests.application.source_runtime_fixture import source_configuration
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_mixed_fixture import MIXED_NOW, MIXED_TEXT, mixed_page
from tests.sources.polymarket_summary_fixture import quoted_market


class PolymarketCheckpointTests(IsolatedAsyncioTestCase):
    async def test_retains_pending_digest_when_restart_observes_same_available_list(self) -> None:
        """Given pending mixed text; When restart changes details/time; Then retain the baseline."""
        parsed = source_configuration([polymarket_config()])
        reports, notifications = Reports(), []
        with (TemporaryDirectory() as directory, https_server() as server,
              patch("relay_engine.sources.polymarket_top10.datetime") as clock):
            settings = SqliteSettings(Path(directory) / "top10.db")
            checkpoints = []
            for cycle in range(2):
                parents = mixed_page()
                clock.now.return_value = MIXED_NOW
                if cycle == 1:
                    clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)
                    parents[0]["markets"] = [quoted_market(prices=("0.9", "0.1"))]
                    parents[1]["markets"] = [quoted_market()]
                async with (
                    open_polling_storage(
                        settings, routing_retry_policy=RoutingRetryPolicy(),
                        delivery_retry_policy=DeliveryRetryPolicy(),
                    ) as storage,
                    polymarket_source(server) as source,
                ):
                    inbox = storage.inbox
                    await inbox.persist_snapshot(parsed.snapshot)
                    runner = SourceRunner(
                        source, inbox, PollBinding("top10", parsed.snapshot.config_hash,
                                                  ExternalIdDedup()),
                        backlog_soft_limit=10, backlog_hard_limit=20, reporter=reports,
                        on_committed=lambda: notifications.append("commit"),
                    )
                    if cycle == 1:
                        server.enqueue(response(parents))
                        suppressed = await source.fetch(await inbox.get_checkpoint("top10"))
                        self.assertEqual(suppressed.events, ())
                        self.assertFalse(suppressed.has_checkpoint)
                        self.assertIsNone(suppressed.checkpoint)
                    server.enqueue(response(parents))
                    await runner.run_once()
                    checkpoints.append(await inbox.get_checkpoint("top10"))
                    pending = await inbox.list_due_events(9_000_000_000_000, 10)
                    self.assertEqual(len(pending), 1)
                    self.assertEqual(pending[0].content, TextContent(text=MIXED_TEXT))
                    self.assertEqual(pending[0].route_config_hash, parsed.snapshot.config_hash)
                    self.assertEqual(await inbox.load_snapshot(parsed.snapshot.config_hash),
                                     parsed.snapshot)
            self.assertEqual(checkpoints[0], checkpoints[1])
            self.assertEqual([report.code for report in reports.items], ["poll_ok", "poll_ok"])

    async def test_revises_occurrences_when_changes_cross_real_sqlite_restarts(self) -> None:
        """Given A-B-A in one bucket; When restarting; Then dedup as selected and advance state."""
        policies: tuple[tuple[bool, DedupConfig, DedupPolicy, tuple[int, int, int]], ...] = (
            (False, DedupConfig(), ExternalIdDedup(), (1, 1, 1)),
            (False, DedupConfig(mode="content_window", window_seconds=300),
             ContentWindowDedup(300), (1, 1, 0)),
            (True, DedupConfig(), ExternalIdDedup(), (1, 1, 1)),
            (True, DedupConfig(mode="content_window", window_seconds=300),
             ExternalIdDedup(), (1, 1, 1)),
        )
        for debug, dedup, policy, expected in policies:
            with self.subTest(debug=debug, dedup=dedup):
                parsed = source_configuration([{
                    **polymarket_config(), "dedup": dedup.model_dump(mode="json"),
                    "options": {"debug": debug},
                }])
                batches: list[SourceBatch] = []
                with TemporaryDirectory() as directory, https_server() as server:
                    settings = SqliteSettings(Path(directory) / "top10.db")
                    for revision, identifier in enumerate(("1", "2", "1"), 1):
                        async with (
                            open_polling_storage(
                                settings, routing_retry_policy=RoutingRetryPolicy(),
                                delivery_retry_policy=DeliveryRetryPolicy(), clock=lambda: 600_000,
                            ) as storage,
                            polymarket_source(server, PolymarketSettings(debug=debug)) as source,
                        ):
                            inbox = storage.inbox
                            await inbox.persist_snapshot(parsed.snapshot)
                            server.enqueue(response([event(identifier, f"Parent {identifier}")]))
                            batch = await source.fetch(await inbox.get_checkpoint("top10"))
                            batches.append(batch)
                            identity = batch.events[0].external_id
                            assert identity is not None
                            self.assertRegex(identity,
                                             rf"^polymarket-top10:v1:{revision}:[0-9a-f]{{64}}$")
                            commit: BatchCommit[DedupPolicy] = BatchCommit(
                                "top10", batch, parsed.snapshot.config_hash, policy,
                            )
                            self.assertEqual(await inbox.commit_batch(commit),
                                             expected[revision - 1])
                            self.assertEqual(await inbox.commit_batch(commit), 0)
                            self.assertEqual(await inbox.get_checkpoint("top10"), {
                                "version": 1, "revision": revision,
                                "last_signature": identity.rsplit(":", 1)[1],
                            })
                            pending = await inbox.list_due_events(600_000, 10)
                            self.assertEqual(len(pending), sum(expected[:revision]))
                self.assertEqual(batches[0].events[0].content, batches[2].events[0].content)
                self.assertNotEqual(batches[0].events[0].content, batches[1].events[0].content)

    async def test_preserves_baseline_when_later_wire_observation_is_invalid(self) -> None:
        """Given a committed baseline; When a later poll fails; Then preserve events and state."""
        parsed = source_configuration([polymarket_config()])
        with TemporaryDirectory() as directory, https_server() as server:
            async with (
                open_polling_storage(
                    SqliteSettings(Path(directory) / "top10.db"),
                    routing_retry_policy=RoutingRetryPolicy(),
                    delivery_retry_policy=DeliveryRetryPolicy(),
                ) as storage,
                polymarket_source(server) as source,
            ):
                inbox = storage.inbox
                await inbox.persist_snapshot(parsed.snapshot)
                reports = Reports()
                runner = SourceRunner(
                    source, inbox, PollBinding("top10", parsed.snapshot.config_hash,
                                              ExternalIdDedup()),
                    backlog_soft_limit=10, backlog_hard_limit=20,
                    reporter=reports, on_committed=lambda: None,
                )
                server.enqueue(response([event("1")]))
                await runner.run_once()
                before = await inbox.get_checkpoint("top10")
                server.enqueue(HttpResponse(body=b'[{"id":"2","volume24hr":NaN}]'))
                await runner.run_once()
                self.assertEqual(await inbox.get_checkpoint("top10"), before)
                self.assertEqual(len(await inbox.list_due_events(9_000_000_000_000, 10)), 1)
                self.assertEqual(reports.items[-1].code, "poll_failed")
