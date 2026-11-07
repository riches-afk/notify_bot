import asyncio
from unittest.mock import patch

from relay_engine.contracts.client import Client
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.repository import (
    CandidateQuery,
    ClaimQuery,
    DeliveryCandidate,
    DeliveryClaim,
)
from tests.application.dispatcher_fixture import DispatcherFixture, turn


class DispatcherLifecycleTests(DispatcherFixture):
    async def test_scans_without_notification_when_a_physical_job_is_still_active(self) -> None:
        """Given active A and future B; When B is due without notify; Then periodic B starts."""
        await self.seed()
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1} "
                 "WHERE target_id='second'")
        repository, runtime = await self.resources(DispatchSettings(scan_interval_seconds=0.005))
        dispatcher = self.dispatcher(repository, runtime)
        first, second = self.factory.clients
        first.gate = asyncio.Event()
        running = asyncio.create_task(dispatcher.run())
        try:
            await asyncio.wait_for(first.entered.wait(), 5)
            self.now += 1

            await asyncio.wait_for(second.entered.wait(), 5)

            self.assertEqual(first.active, 1)
            self.assertEqual(len(second.sent), 1)
        finally:
            dispatcher.stop()
            first.gate.set()
            await asyncio.wait_for(running, 5)

    async def test_rejects_overlapping_entries_when_run_once_owns_claims(self) -> None:
        """Given an active invocation; When either entry overlaps; Then reject immediately."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        gate = asyncio.Event()
        for client in self.factory.clients:
            client.gate = gate
        running = asyncio.create_task(dispatcher.run_once())
        try:
            await asyncio.wait_for(self.factory.clients[0].entered.wait(), 5)

            with self.assertRaises(ValueConstraintError):
                await dispatcher.run_once()
            with self.assertRaises(ValueConstraintError):
                await dispatcher.run()

            self.assertFalse(running.done())
        finally:
            gate.set()
            await asyncio.wait_for(running, 5)

    async def test_bounds_bad_candidate_work_when_an_invalid_target_has_a_backlog(self) -> None:
        """Given sixty invalid older A rows; When scanning fifty; Then B gets useful work."""
        await self.seed(60)
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE target_id='first'")
        repository, runtime = await self.resources()
        self.factory.clients[0].validation_error = SendError("permanent")
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once(50)

        self.assertEqual(claimed, 49)
        self.assertEqual(len(self.factory.clients[1].sent), 49)
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='dead'"), 1)
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries "
                                     "WHERE target_id='first'"), 0)

    async def test_refunds_claim_when_stop_arrives_before_claim_returns(self) -> None:
        """Given a successful exact claim; When stop precedes its return; Then release it once."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        original = repository.claim_due

        async def stopping(query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
            claims = await original(query)
            dispatcher.stop()
            return claims

        with patch.object(repository, "claim_due", stopping):
            count = await dispatcher.run_once()

        self.assertEqual(count, 1)
        self.assertEqual(sum(len(client.sent) for client in self.factory.clients), 0)
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts "
                                     "WHERE error_code='send_not_started'"), 1)

    async def test_refunds_claim_when_send_task_is_cancelled_before_first_execution(self) -> None:
        """Given a queued task; When cancellation wins coroutine entry; Then coordinator refunds."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        original = dispatcher._jobs.start

        def cancel_before_entry(claim: DeliveryClaim, client: Client) -> None:
            original(claim, client)
            dispatcher._jobs.tasks[-1].cancel()

        with patch.object(dispatcher._jobs, "start", cancel_before_entry):
            claimed = await dispatcher.run_once(1)

        self.assertEqual(claimed, 1)
        self.assertEqual(sum(len(client.sent) for client in self.factory.clients), 0)
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())
        self.assertEqual(dispatcher._jobs.tasks, ())

    async def test_enforces_limit_when_the_public_invocation_is_invalid(self) -> None:
        """Given invalid public limits; When invoking; Then reject without any claim."""
        await self.seed()
        repository, runtime = await self.resources()
        for limit in (0, 1001):
            dispatcher = self.dispatcher(repository, runtime)
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                await dispatcher.run_once(limit)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 0)

    async def test_drains_known_unstarted_refund_when_the_invocation_is_cancelled(self) -> None:
        """Given an unstarted job; When refund is interrupted; Then finish refund first."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        refund_entered, refund_gate = asyncio.Event(), asyncio.Event()
        original_release = repository.release_unstarted
        original_start = dispatcher._jobs.start

        async def release(claim: DeliveryClaim) -> bool:
            refund_entered.set()
            await refund_gate.wait()
            return await original_release(claim)

        def cancelled(claim: DeliveryClaim, client: Client) -> None:
            original_start(claim, client)
            dispatcher._jobs.tasks[-1].cancel()

        with patch.object(repository, "release_unstarted", release), patch.object(
            dispatcher._jobs, "start", cancelled,
        ):
            running = asyncio.create_task(dispatcher.run_once(1))
            try:
                await asyncio.wait_for(refund_entered.wait(), 5)
                running.cancel()
                await turn()
                await turn()

                self.assertFalse(running.done())
                self.assertEqual(len(dispatcher._admission.active_ids), 1)
            finally:
                refund_gate.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_preserves_notification_when_it_arrives_inside_the_scan(self) -> None:
        """Given a notification during scan; When the scan returns; Then waiting sees the signal."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        original = repository.list_due_candidates
        notified = False
        waits: list[bool] = []

        async def candidates(query: CandidateQuery) -> tuple[DeliveryCandidate, ...]:
            nonlocal notified
            if not notified:
                notified = True
                dispatcher.notify()
                return ()
            return await original(query)

        async def wait(wake: asyncio.Event) -> None:
            waits.append(wake.is_set())
            await wake.wait()

        with patch.object(repository, "list_due_candidates", candidates):
            running = asyncio.create_task(dispatcher.run(wait=wait))
            try:
                await asyncio.wait_for(self.factory.clients[1].entered.wait(), 5)

                self.assertTrue(waits[0])
                self.assertEqual(len(self.factory.clients[1].sent), 1)
            finally:
                dispatcher.stop()
                await asyncio.wait_for(running, 5)
