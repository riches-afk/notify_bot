import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.polling import SourceError
from tests.application.polymarket_llm_delivery_data import (
    CHECKPOINT,
    IDENTITY,
    ORIGINAL_TEXT,
    election_page,
)
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_fixture import response


class PolymarketLlmDeliveryFaultTests(PolymarketLlmDeliveryFixture):
    async def test_propagates_original_fault_when_completion_fails_unexpectedly(self) -> None:
        # Given a programming fault or a timeout not owned by the summary deadline.
        for fault in (RuntimeError("programming-canary"), TimeoutError("foreign-timeout-canary"),
                      SourceError("request"), SourceError("limit")):
            with self.subTest(fault=type(fault)):
                self.service.error = fault
                self.server.enqueue(response(election_page()))
                # When native deferred completion raises before the SQLite commit.
                with self.assertRaises(type(fault)) as raised:
                    async with self.scope(self.configure()):
                        await self.poll()
                # Then no successful fallback, checkpoint or delivery conceals the same fault.
                self.assertIs(raised.exception, fault)
                self.assert_counts(0, 0)
                self.assertEqual(self.reports.items, [])
                self.assertTrue(all(client.sent == [] for client in self.clients.clients))

    async def test_preserves_atomic_state_when_sqlite_rejects_the_chosen_event(self) -> None:
        # Given successful inference and a real SQLite constraint failure at event insertion.
        parsed = self.configure()
        self.server.enqueue(response(election_page()))
        with self.assertRaises(StorageError):
            async with self.scope(parsed):
                with closing(sqlite3.connect(self.path)) as connection:
                    connection.executescript(
                        "CREATE TRIGGER s5_reject_event BEFORE INSERT ON incoming_events "
                        "BEGIN SELECT RAISE(ABORT, 'synthetic constraint'); END;",
                    )
                # When SourceRunner commits the chosen text and checkpoint atomically.
                await self.poll()
        # Then storage failure propagates and neither half of the batch is durable.
        self.assertEqual(len(self.service.calls), 1)
        self.assert_counts(0, 0)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM source_state",
            ).fetchone(), (0,))
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.clients.clients[-1].sent, [])

    async def test_propagates_observer_fault_when_fallback_reporting_raises(self) -> None:
        # Given invalid model output and a faulty configured report observer.
        self.service.text = "{"
        original_emit = self.reports.emit
        for fault in (RuntimeError("observer-canary"), SourceError("request"),
                      SourceError("limit")):
            with self.subTest(fault=type(fault), code=str(fault)):
                self.server.enqueue(response(election_page()))

                def fail_fallback(report: PollingReport, error: Exception = fault) -> None:
                    if report.code == "summary_shortening_fallback":
                        raise error
                    original_emit(report)

                # When only the fallback observer raises inside native completion.
                with (patch.object(self.reports, "emit", side_effect=fail_fallback),
                      self.assertRaises(type(fault)) as raised):
                    async with self.scope(self.configure()):
                        await self.poll()
                # Then the same fault escapes without a fabricated poll_failed report.
                self.assertIs(raised.exception, fault)
                self.assert_counts(0, 0)
                self.assertEqual(self.reports.items, [])
                self.assertEqual(self.clients.clients[-1].sent, [])

    async def test_drains_without_commit_when_native_completion_is_cancelled(self) -> None:
        # Given an admitted inference that holds its physical cancellation cleanup.
        self.summary_timeout = 10
        self.service.blocked = True

        async def expire_grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            return await asyncio.wait(pending, timeout=0)

        self.enterContext(patch("relay_engine.application.polling_lifecycle.wait", expire_grace))
        self.server.enqueue(response(election_page()))
        async with self.scope(self.configure()) as session:
            polling = asyncio.create_task(self.scheduler.jobs[0].operation())
            try:
                await asyncio.wait_for(self.service.entered.wait(), 5)
                # When callback cancellation expires shutdown grace before inference cleanup.
                polling.cancel()
                await asyncio.wait_for(self.service.cancelled.wait(), 5)
                polling.cancel()
                self.assertFalse(polling.done())
                self.assertFalse(self.service.finished.is_set())
                self.assert_counts(0, 0)
                self.assertIsNone(await session.repository.get_checkpoint("feed"))
            finally:
                self.service.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(polling, 5)
        # Then cancellation propagates after drain and never becomes a fallback delivery.
        self.assertTrue(self.service.finished.is_set())
        self.assertEqual(len(self.service.calls), 1)
        self.assert_counts(0, 0)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.clients.clients[-1].sent, [])

    async def test_commits_original_after_drain_when_native_summary_timeout_expires(self) -> None:
        # Given the integration's own deadline and delayed physical cancellation cleanup.
        self.summary_timeout = 0.01
        self.service.blocked = True
        self.server.enqueue(response(election_page()))
        async with self.scope(self.configure()) as session:
            polling = asyncio.create_task(self.scheduler.jobs[0].operation())
            try:
                # When the owned timeout cancels inference but cleanup has not finished.
                await asyncio.wait_for(self.service.cancelled.wait(), 5)
                self.assertFalse(polling.done())
                self.assertEqual(self.reports.items, [])
                self.assert_counts(0, 0)
                self.assertIsNone(await session.repository.get_checkpoint("feed"))
            finally:
                self.service.release.set()
                await asyncio.wait_for(polling, 5)
            request = await self.deliver(session)
            checkpoint = await session.repository.get_checkpoint("feed")
        # Then one timeout fallback reaches SQLite and destination only after physical drain.
        self.assertTrue(self.service.finished.is_set())
        self.assert_durable(request, ORIGINAL_TEXT, identity=IDENTITY)
        self.assertEqual(checkpoint, CHECKPOINT)
        self.assertEqual(len(self.service.calls), 1)
        self.assertEqual([report.code for report in self.reports.items], [
            "summary_shortening_fallback", "poll_ok",
        ])
        detail = self.reports.items[0].detail
        assert detail is not None
        self.assertEqual((detail.stage, detail.failure_code), ("call", "call_timeout"))
