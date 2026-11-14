import asyncio
from unittest.mock import patch

from tests.application.delivery_diagnostic_fixture import DeliveryDiagnosticFixture
from tests.application.dispatcher_fixture import turn


class DeliveryDiagnosticDrainTests(DeliveryDiagnosticFixture):
    async def test_reports_unknown_after_physical_drain_when_timeout_expires(self) -> None:
        """Given held physical work; When deadline expires; Then no drained result until return."""
        repository, runtime, client = await self.physical()
        dispatcher = self.traced(repository, runtime)
        deadlines: list[asyncio.Timeout] = []
        original_timeout = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            deadline = original_timeout(seconds)
            deadlines.append(deadline)
            return deadline

        with patch("relay_engine.application.delivery_jobs.asyncio.timeout", timeout):
            running = asyncio.create_task(dispatcher.run_once(1))
            try:
                await asyncio.wait_for(client.physical_entered.wait(), 5)
                future = next(iter(client.runner._active))
                cancelled = asyncio.Event()
                original_cancel = future.cancel

                def cancel() -> bool:
                    cancelled.set()
                    return original_cancel()

                with patch.object(future, "cancel", cancel):
                    deadlines[0].reschedule(asyncio.get_running_loop().time())
                    await asyncio.wait_for(cancelled.wait(), 5)
                self.assertEqual([record.detail.outcome for record in self.records("send")],
                                 ["started"])
                self.assertEqual(len(dispatcher._admission.active_ids), 1)
                self.monotime = 0.125
            finally:
                client.release.set()
                await asyncio.wait_for(running, 5)

        records = self.diagnostics.drain_records()
        send = [record.detail for record in records if record.detail.stage == "send"]
        self.assertEqual([(detail.outcome, detail.reason, detail.measurements.duration_ms)
                          for detail in send], [("unknown", "timeout", 125)])
        ack = [record.detail for record in records if record.detail.stage == "settle"][-1]
        self.assertEqual((ack.outcome, ack.reason, ack.measurements.changed),
                         ("succeeded", "timeout", True))
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "unknown")

    async def test_emits_no_ack_when_shutdown_cancellation_drains_a_late_error(self) -> None:
        """Given a late defect; When cancelled repeatedly; Then drain without settlement."""
        repository, runtime, client = await self.physical()
        client.physical_error = RuntimeError("private physical error")
        dispatcher = self.traced(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            running.cancel()
            for _ in range(3):
                await turn()
                running.cancel()
                self.assertFalse(running.done())
            records = self.diagnostics.drain_records()
            self.assertEqual([record.detail.outcome for record in records
                              if record.detail.stage == "send"], ["started"])
        finally:
            client.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)

        records = self.diagnostics.drain_records()
        self.assertFalse(any(record.detail.stage == "settle" for record in records))
        self.assertEqual([(record.detail.outcome, record.detail.reason) for record in records
                          if record.detail.stage == "send"], [("cancelled", "shutdown")])
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "started")
        self.assertEqual(dispatcher._admission.active_ids, ())
