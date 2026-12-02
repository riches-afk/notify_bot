import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonValue, SourceBatch, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config_schema import DedupConfig
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_fixture import polymarket_config
from tests.application.polymarket_tag_checkpoint_fixture import PolymarketTagCheckpointFixture
from tests.application.source_runtime_fixture import source_configuration
from tests.sources.polymarket_fixture import event, response


class PolymarketTagCheckpointTests(PolymarketTagCheckpointFixture):
    async def test_retains_original_pending_when_exclusions_are_enabled_after_restart(self) -> None:
        """Given legacy pending A; When policy is enabled on restart; Then retain A unchanged."""
        original = self.parsed.snapshot
        async with self.session() as (inbox, _, runner):
            self.server.enqueue(response([event("101", "Original parent")]))
            await runner.run_once()
            checkpoint = await inbox.get_checkpoint("top10")
            pending = await inbox.list_due_events(self.now_ms, 10)
            self.assertEqual(len(pending), 1)
            self.assertEqual(checkpoint, {
                "version": 1, "revision": 1, "last_signature": sha256(b'["101"]').hexdigest(),
            })
            assert isinstance(pending[0].content, TextContent)
            self.assertEqual(pending[0].content.text,
                             "Polymarket · TOP 10\n\n01 · Original parent "
                             "(https://polymarket.com/event/event-101)\nVol：12.5 · Mkts：0/0")
            self.assertIsNotNone(pending[0].content.presentation)
        async with self.session(frozenset({"1", "21"})) as (inbox, source, runner):
            self.server.enqueue(response([event("101", "Changed title")]))
            self.assertEqual(await source.fetch(await inbox.get_checkpoint("top10")),
                             SourceBatch(events=()))
            self.server.enqueue(response([event("101", "Changed title")]))
            await runner.run_once()
            self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
            self.assertEqual(await inbox.list_due_events(self.now_ms, 10), pending)
            self.assertEqual(pending[0].route_config_hash, original.config_hash)
            self.assertEqual(await inbox.load_snapshot(original.config_hash), original)
        self.assertEqual([item.code for item in self.reports.items], ["poll_ok", "poll_ok"])

    async def test_preserves_revision_when_tag_or_core_pages_fail_before_valid_b(self) -> None:
        """Given durable A; When four invalid pages precede B; Then only B advances revision."""
        excluded: dict[str, JsonValue] = {**event("102"), "tags": [{"id": "1"}]}
        failures: tuple[tuple[str, list[dict[str, JsonValue]]], ...] = (
            ("excluded", [excluded, event("103")]),
            ("malformed", [{**event("102"), "tags": [{"id": 21}]}]),
            ("over_ten", [excluded, *[event(str(i)) for i in range(103, 113)]]),
            ("duplicate", [excluded, event("102")]),
        )
        async with self.session(frozenset({"1"})) as (inbox, _, runner):
            self.server.enqueue(response([event("101")]))
            await runner.run_once()
            checkpoint = await inbox.get_checkpoint("top10")
            pending = await inbox.list_due_events(self.now_ms, 10)
            self.assertEqual(len(pending), 1)
            for label, page in failures:
                with self.subTest(page=label):
                    self.server.enqueue(response(page))
                    await runner.run_once()
                    report = self.reports.items[-1]
                    self.assertEqual((report.code, report.reason), ("poll_failed", "mapping"))
                    self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                    self.assertEqual(await inbox.list_due_events(self.now_ms, 10), pending)
            self.server.enqueue(response([event("102")]))
            await runner.run_once()
            self.assertEqual(await inbox.get_checkpoint("top10"), {
                "version": 1, "revision": 2, "last_signature": sha256(b'["102"]').hexdigest(),
            })
            self.assertEqual(len(await inbox.list_due_events(self.now_ms, 10)), 2)
            self.assertEqual(self.reports.items[-1].code, "poll_ok")
        self.assertEqual([item.code for item in self.reports.items],
                         ["poll_ok"] + ["poll_failed"] * len(failures) + ["poll_ok"])

    async def test_suppresses_empty_when_enabled_empty_checkpoint_survives_restart(self) -> None:
        """Given an enabled empty digest; When restarted empty; Then retain exact text and state."""
        policy = frozenset({"21"})
        signature = sha256(b"[]").hexdigest()
        async with self.session(policy) as (inbox, source, runner):
            self.server.enqueue(response([]))
            batch = await source.fetch(await inbox.get_checkpoint("top10"))
            self.assertTrue(batch.has_checkpoint)
            self.assertEqual(len(batch.events), 1)
            self.assertEqual(batch.events[0].external_id, f"polymarket-top10:v1:1:{signature}")
            assert isinstance(batch.events[0].content, TextContent)
            self.assertEqual(batch.events[0].content.text,
                             "Polymarket · TOP 10\n\nNo matching active events available.")
            self.assertIsNotNone(batch.events[0].content.presentation)
            self.server.enqueue(response([]))
            await runner.run_once()
            self.assertEqual(await inbox.get_checkpoint("top10"), {
                "version": 1, "revision": 1, "last_signature": signature,
            })
            pending = await inbox.list_due_events(self.now_ms, 10)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].content, batch.events[0].content)
        async with self.session(policy) as (inbox, source, runner):
            self.server.enqueue(response([]))
            self.assertEqual(await source.fetch(await inbox.get_checkpoint("top10")),
                             SourceBatch(events=()))
            self.server.enqueue(response([]))
            await runner.run_once()
            self.assertEqual(await inbox.get_checkpoint("top10"), batch.checkpoint)
            self.assertEqual(await inbox.list_due_events(self.now_ms, 10), pending)
            self.assertEqual(self.reports.items[-1].code, "poll_ok")

    async def test_suppresses_refresh_when_policies_change_without_ordered_id_changes(self) -> None:
        """Given A; When exclusions enable, change, reorder and clear; Then emit no refresh."""
        async with self.session() as (inbox, _, runner):
            self.server.enqueue(response([event("101"), event("102")]))
            await runner.run_once()
            checkpoint = await inbox.get_checkpoint("top10")
            pending = await inbox.list_due_events(self.now_ms, 10)
            self.assertEqual(len(pending), 1)
        for configured in (("1",), ("21", "100639"), ("100639", "21"), ()):
            with self.subTest(exclusions=configured):
                async with self.session(frozenset(configured)) as (inbox, source, runner):
                    self.server.enqueue(response([event("101"), event("102")]))
                    self.assertEqual(await source.fetch(await inbox.get_checkpoint("top10")),
                                     SourceBatch(events=()))
                    self.server.enqueue(response([event("101"), event("102")]))
                    await runner.run_once()
                    self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                    self.assertEqual(await inbox.list_due_events(self.now_ms, 10), pending)
                    self.assertEqual(self.reports.items[-1].code, "poll_ok")

    async def test_advances_atomically_when_order_membership_and_dedup_change(self) -> None:
        """Given A-B-A then new membership in one bucket; When committed; Then honor dedup."""
        policies: tuple[tuple[DedupConfig, DedupPolicy, tuple[int, ...]], ...] = (
            (DedupConfig(), ExternalIdDedup(), (1, 1, 1, 1)),
            (DedupConfig(mode="content_window", window_seconds=300),
             ContentWindowDedup(300), (1, 1, 0, 1)),
        )
        observations = (("101", "102"), ("102", "101"), ("101", "102"), ("101", "103"))
        for dedup, policy, expected in policies:
            with self.subTest(dedup=dedup), TemporaryDirectory() as directory:
                self.settings = SqliteSettings(Path(directory) / "dedup.db")
                self.policy = policy
                self.parsed = source_configuration([{
                    **polymarket_config(), "dedup": dedup.model_dump(mode="json"),
                }])
                batches: list[SourceBatch] = []
                checkpoint: JsonValue = None
                for revision, ids in enumerate(observations, 1):
                    async with self.session(frozenset({"1"})) as (inbox, source, runner):
                        self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                        page = [event(identifier, f"Parent {identifier}") for identifier in ids]
                        self.server.enqueue(response(page))
                        batch = await source.fetch(checkpoint)
                        batches.append(batch)
                        signature = sha256(json.dumps(
                            list(ids), ensure_ascii=False, separators=(",", ":"),
                        ).encode("utf-8")).hexdigest()
                        self.assertTrue(batch.has_checkpoint)
                        self.assertEqual(len(batch.events), 1)
                        self.assertEqual(batch.events[0].external_id,
                                         f"polymarket-top10:v1:{revision}:{signature}")
                        checkpoint = {
                            "version": 1, "revision": revision, "last_signature": signature,
                        }
                        self.assertEqual(batch.checkpoint, checkpoint)
                        commit: BatchCommit[DedupPolicy] = BatchCommit(
                            "top10", batch, self.parsed.snapshot.config_hash, policy,
                        )
                        self.assertEqual(await inbox.commit_batch(commit), expected[revision - 1])
                        self.assertEqual(await inbox.commit_batch(commit), 0)
                        self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                        self.server.enqueue(response(page))
                        await runner.run_once()
                        self.assertEqual(self.reports.items[-1].code, "poll_ok")
                        self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                        self.assertEqual(len(await inbox.list_due_events(self.now_ms, 10)),
                                         sum(expected[:revision]))
                self.assertEqual(batches[0].events[0].content, batches[2].events[0].content)
                async with self.session(frozenset({"1"})) as (inbox, _, _):
                    self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                    self.assertEqual(len(await inbox.list_due_events(self.now_ms, 10)),
                                     sum(expected))

    async def test_repeats_occurrence_when_changed_observation_is_not_committed(self) -> None:
        """Given durable A and uncommitted B; When B is retried after reopen; Then keep its ID."""
        policy = frozenset({"1"})
        async with self.session(policy) as (inbox, _, runner):
            self.server.enqueue(response([event("101")]))
            await runner.run_once()
            checkpoint = await inbox.get_checkpoint("top10")
            pending = await inbox.list_due_events(self.now_ms, 10)
            self.assertEqual(len(pending), 1)
        retries: list[SourceBatch] = []
        for _ in range(2):
            async with self.session(policy) as (inbox, source, _):
                self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                self.server.enqueue(response([event("102")]))
                retries.append(await source.fetch(await inbox.get_checkpoint("top10")))
                self.assertEqual(await inbox.get_checkpoint("top10"), checkpoint)
                self.assertEqual(await inbox.list_due_events(self.now_ms, 10), pending)
        self.assertEqual(retries[0], retries[1])
        self.assertTrue(retries[0].has_checkpoint)
        self.assertEqual(len(retries[0].events), 1)
        self.assertEqual(retries[0].events[0].external_id,
                         "polymarket-top10:v1:2:" + sha256(b'["102"]').hexdigest())
        async with self.session(policy) as (inbox, _, runner):
            self.server.enqueue(response([event("102")]))
            await runner.run_once()
            self.assertEqual(await inbox.get_checkpoint("top10"), retries[0].checkpoint)
            self.assertEqual(len(await inbox.list_due_events(self.now_ms, 10)), 2)
