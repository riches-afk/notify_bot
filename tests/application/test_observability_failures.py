import asyncio
from collections.abc import Awaitable, Callable
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.observed_deliveries import ObservedDeliveryRepository
from relay_engine.application.observed_inbox import ObservedPollingRepository
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import SendResult, SourceBatch
from relay_engine.domain.repository import BatchCommit, DeliveryClaim
from relay_engine.domain.routing_errors import RoutingFailure
from tests.application.polling_fixture import PollingFixture
from tests.infrastructure.delivery_fixture import DeliveryFixture


class InboxAcknowledgementFailureTests(PollingFixture):
    async def test_emits_no_ack_when_routing_or_ingestion_raises_or_is_cancelled(self) -> None:
        """Given interrupted writes; When their await raises; Then preserve errors without acks."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        async with self.scope() as session:
            repository = ObservedPollingRepository(session.repository, telemetry)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=()), self.parsed.snapshot.config_hash, ExternalIdDedup(),
            )
            actions: tuple[tuple[str, Callable[[], Awaitable[int | None]]], ...] = (
                ("commit_batch", lambda: repository.commit_batch(commit)),
                ("complete_routing", lambda: repository.complete_routing("event", ())),
                ("fail_routing", lambda: repository.fail_routing(
                    "event", RoutingFailure("processor_failed"),
                )),
            )

            for name, action in actions:
                for failure in (StorageError("io"), asyncio.CancelledError()):
                    with (self.subTest(operation=name, failure=type(failure)),
                          patch.object(session.repository, name, side_effect=failure),
                          self.assertRaises(type(failure)) as raised):
                        await action()
                    self.assertIs(raised.exception, failure)

        self.assertEqual(telemetry.drain_records(), ())
        self.assertTrue(all(count.calls == 0 for count in telemetry.sample(2).operations))


class DeliveryAcknowledgementFailureTests(DeliveryFixture):
    async def test_emits_no_ack_when_each_delivery_write_raises_or_is_cancelled(self) -> None:
        """Given interrupted delivery writes; When awaited; Then propagate without outcomes."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        candidate = await self.candidate()
        claim = await self.claim()
        repository = ObservedDeliveryRepository(self.repository, telemetry)

        actions: tuple[tuple[str, Callable[[], Awaitable[bool | int]]], ...] = (
            ("finish_success", lambda: repository.finish_success(claim, SendResult())),
            ("finish_failure", lambda: repository.finish_failure(claim, SendError("unknown"))),
            ("reject_delivery", lambda: repository.reject_delivery(
                candidate, SendError("permanent"),
            )),
            ("release_unstarted", lambda: repository.release_unstarted(claim)),
            ("recover_expired_claims", lambda: repository.recover_expired_claims(self.now)),
        )

        for name, action in actions:
            for failure in (StorageError("io"), asyncio.CancelledError()):
                with (self.subTest(operation=name, failure=type(failure)),
                      patch.object(self.repository, name, side_effect=failure),
                      self.assertRaises(type(failure)) as raised):
                    await action()
                self.assertIs(raised.exception, failure)

        self.assertEqual(telemetry.drain_records(), ())
        self.assertTrue(all(count.calls == 0 for count in telemetry.sample(2).operations))

    async def test_counts_no_ack_when_durable_success_is_cancelled_before_return(self) -> None:
        """Given persisted settlement; When its return is cancelled; Then keep ack-only counts."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        repository = ObservedDeliveryRepository(self.repository, telemetry)
        claim = await self.claim()
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.repository.finish_success

        async def held(value: DeliveryClaim, result: SendResult) -> bool:
            acknowledged = await original(value, result)
            entered.set()
            await release.wait()
            return acknowledged

        with patch.object(self.repository, "finish_success", held):
            operation = asyncio.create_task(repository.finish_success(claim, SendResult()))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                operation.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await operation
            finally:
                release.set()
                await asyncio.gather(operation, return_exceptions=True)

        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries WHERE status='succeeded'"), 1)
        self.assertEqual(telemetry.drain_records(), ())
