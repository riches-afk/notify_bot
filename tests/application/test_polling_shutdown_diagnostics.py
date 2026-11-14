import asyncio
from unittest.mock import patch

from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.domain.diagnostics import LifecycleDetail
from tests.application.polling_fixture import PollingFixture, turn
from tests.application.test_runtime_failures import FalsyFailure


class PollingShutdownDiagnosticsTests(PollingFixture):
    async def test_observes_shared_grace_when_cancellation_has_a_physical_tail(self) -> None:
        """Given a held Source; When shared grace expires; Then report drain only after release."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 123)
        expire, entered = asyncio.Event(), asyncio.Event()
        budgets: list[float] = []

        async def grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            budgets.append(options["timeout"])
            entered.set()
            await expire.wait()
            return await asyncio.wait(pending, timeout=0)

        with patch("relay_engine.application.polling_lifecycle.wait", grace):
            async with self.scope(diagnostics=diagnostics) as session:
                running = await self.start(session)
                source = self.sources.sources[0]
                source.release.clear()
                polling = asyncio.create_task(self.scheduler.jobs[0].operation())
                await asyncio.wait_for(source.entered.wait(), 5)
                session.stop()
                await asyncio.wait_for(entered.wait(), 5)
                deadline = session._lifecycle._deadline
                closing = asyncio.create_task(session.aclose())
                expire.set()
                try:
                    await asyncio.wait_for(source.cancelled.wait(), 5)
                    for _ in range(2):
                        closing.cancel()
                        session.stop()
                        await turn()
                        self.assertFalse(closing.done())
                    self.assertEqual(session._lifecycle._deadline, deadline)
                    details = [item.detail for item in diagnostics.drain_records()]
                    self.assertFalse(any(item.stage == "commit" and item.outcome == "succeeded"
                                         for item in details))
                    self.assertEqual([item.stage for item in details
                                      if isinstance(item, LifecycleDetail)],
                                     ["admission_closed", "grace_expired", "cancel_requested"])
                    self.assertFalse(source.closed)
                finally:
                    source.release.set()
                    await asyncio.gather(polling, return_exceptions=True)
                    await asyncio.wait_for(running, 5)
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(closing, 5)

        self.assertEqual(len(budgets), 1)
        self.assertLessEqual(budgets[0], 30)
        self.assertEqual([(item.detail.stage, item.detail.outcome)
                          for item in diagnostics.drain_records()
                          if isinstance(item.detail, LifecycleDetail)], [("drained", "succeeded")])

    async def test_reports_failed_drain_when_owned_fatal_is_falsy(self) -> None:
        """Given a falsy Source fatal; When closing; Then keep identity and fixed fatal reason."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 123)
        failure = FalsyFailure("https://user:secret@private.invalid/")
        with self.assertRaises(FalsyFailure) as raised:
            async with self.scope(diagnostics=diagnostics) as session:
                self.sources.sources[0].error = failure
                running = await self.start(session)
                await self.scheduler.jobs[0].operation()
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        details = [item.detail for item in diagnostics.drain_records()]
        self.assertEqual([(item.stage, item.outcome, item.reason) for item in details
                          if isinstance(item, LifecycleDetail)], [
            ("admission_closed", "succeeded", "fatal"), ("drained", "failed", "fatal"),
        ])
        self.assertNotIn("secret", repr(details))
