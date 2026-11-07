import asyncio
from unittest.mock import patch

from relay_engine.domain.errors import SendError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from tests.infrastructure.delivery_gate import DeliveryGateFixture


class DeliveryCancellationTests(DeliveryGateFixture):
    async def test_drains_rollback_before_unlock_when_claim_is_cancelled_twice(self) -> None:
        """Given blocked claim SQL; When cancelled twice; Then rollback before another claim."""
        before = self.state()
        self.sql("""CREATE TRIGGER pause_attempt BEFORE INSERT ON delivery_attempts
            BEGIN SELECT test_delivery_pause(); END;""")
        writer = asyncio.create_task(self.repository.claim_due(ClaimQuery(self.now, 100, 1)))
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                writer.cancel()
                survivor = asyncio.create_task(self.repository.claim_due(
                    ClaimQuery(self.now, 100, 1),
                ))
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                self.assertTrue(self.session._lock.locked())
                self.assertFalse(writer.done())
                self.assertFalse(survivor.done())
                self.assertEqual(self.state(), before)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
                claims = await asyncio.wait_for(survivor, 5)
        finally:
            self.release.set()

        self.assertEqual(len(claims), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 1)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual([sql for sql in self.traces
                          if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"}],
                         ["BEGIN IMMEDIATE", "ROLLBACK", "BEGIN IMMEDIATE", "COMMIT"])

    async def test_recovers_persisted_truth_when_queued_claim_commit_is_cancelled(self) -> None:
        """Given queued claim COMMIT; When cancelled; Then keep ownership until lease recovery."""
        await self.gate_commit()
        writer = asyncio.create_task(self.repository.claim_due(ClaimQuery(self.now, 100, 1)))

        await self.cancel_at_gate(writer)

        persisted = self.state()
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='sending'"), 1)
        self.assertEqual(self.rows("SELECT attempt_no, outcome FROM delivery_attempts"),
                         ((1, "started"),))
        await self.repositories.aclose()
        self.repository = await self.open_repository()
        self.assertEqual(self.state(), persisted)
        self.now += 100
        self.assertEqual(await self.repository.recover_expired_claims(self.now), 1)
        self.assertEqual(self.rows("SELECT attempt_no, outcome FROM delivery_attempts"),
                         ((1, "unknown"),))
        self.assertEqual(self.scalar("SELECT attempts FROM deliveries WHERE status='retry'"), 1)

    async def test_keeps_success_when_queued_finish_commit_is_cancelled(self) -> None:
        """Given queued success COMMIT; When cancelled and reopened; Then retain one completion."""
        claim = await self.claim()
        await self.gate_commit()
        writer = asyncio.create_task(self.repository.finish_success(
            claim, SendResult(remote_message_id="saved"),
        ))

        await self.cancel_at_gate(writer)

        persisted = self.state()
        await self.repositories.aclose()
        self.repository = await self.open_repository()
        self.assertFalse(await self.repository.finish_success(claim, SendResult()))
        self.assertEqual(self.state(), persisted)
        self.assertEqual(self.rows("SELECT outcome FROM delivery_attempts"), (("success",),))
        self.assertEqual(self.scalar("SELECT remote_message_id FROM deliveries "
                                     "WHERE target_id='first'"), "saved")

    async def test_keeps_one_dlq_when_queued_failure_commit_is_cancelled(self) -> None:
        """Given queued death COMMIT; When cancelled and reopened; Then retain exactly one DLQ."""
        claim = await self.claim()
        await self.gate_commit()
        writer = asyncio.create_task(self.repository.finish_failure(claim, SendError("permanent")))

        await self.cancel_at_gate(writer)

        persisted = self.state()
        await self.repositories.aclose()
        self.repository = await self.open_repository()
        self.assertFalse(await self.repository.finish_failure(claim, SendError("permanent")))
        self.assertEqual(self.state(), persisted)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters WHERE state='open'"), 1)

    async def test_undoes_death_when_dlq_sql_is_cancelled_twice(self) -> None:
        """Given blocked DLQ SQL; When cancelled twice; Then undo death and its history."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER pause_dlq BEFORE INSERT ON dead_letters
            BEGIN SELECT test_delivery_pause(); END;""")
        writer = asyncio.create_task(self.repository.finish_failure(claim, SendError("permanent")))

        await self.cancel_at_gate(writer)

        self.assertEqual(self.state(), before)
        self.assertTrue(await self.repository.finish_failure(claim, SendError("permanent")))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)

    async def test_undoes_recovery_when_history_sql_is_cancelled_twice(self) -> None:
        """Given blocked recovery SQL; When cancelled twice; Then keep old ownership and budget."""
        await self.claim()
        self.now += 120_000
        before = self.state()
        self.sql("""CREATE TRIGGER pause_recovery BEFORE UPDATE ON delivery_attempts
            BEGIN SELECT test_delivery_pause(); END;""")
        writer = asyncio.create_task(self.repository.recover_expired_claims(self.now))

        await self.cancel_at_gate(writer)

        self.assertEqual(self.state(), before)
        self.assertEqual(await self.repository.recover_expired_claims(self.now), 1)

    async def test_serializes_reads_when_claim_transaction_is_uncommitted(self) -> None:
        """Given blocked claim SQL; When reading candidates and snapshot; Then wait for commit."""
        self.sql("""CREATE TRIGGER pause_attempt BEFORE INSERT ON delivery_attempts
            BEGIN SELECT test_delivery_pause(); END;""")
        writer = asyncio.create_task(self.repository.claim_due(ClaimQuery(self.now, 100, 1)))
        started = asyncio.Event()

        async def read() -> None:
            started.set()
            snapshot = await self.repository.read_snapshot_for_delivery(self.snapshot.config_hash)
            self.assertEqual(snapshot, self.snapshot)
            candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))
            self.assertEqual(len(candidates), 1)

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(read())
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(reader.done())
        finally:
            self.release.set()
        await asyncio.wait_for(asyncio.gather(writer, reader), 5)
        commit = self.traces.index("COMMIT")
        snapshot_read = next(index for index, sql in enumerate(self.traces)
                             if sql.startswith("SELECT rules_json FROM routing_snapshots"))
        self.assertGreater(snapshot_read, commit)

    async def test_keeps_writer_ownership_when_a_serialized_read_is_cancelled(self) -> None:
        """Given a blocked writer and queued reader; When reader cancels; Then writer can commit."""
        self.sql("""CREATE TRIGGER pause_attempt BEFORE INSERT ON delivery_attempts
            BEGIN SELECT test_delivery_pause(); END;""")
        writer = asyncio.create_task(self.repository.claim_due(ClaimQuery(self.now, 100, 1)))
        started = asyncio.Event()

        async def read() -> None:
            started.set()
            await self.repository.list_due_candidates(CandidateQuery(self.now, 1))

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(read())
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(reader.done())
            reader.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(reader, 5)
            self.assertTrue(self.session._lock.locked())
        finally:
            self.release.set()
        claims = await asyncio.wait_for(writer, 5)

        self.assertEqual(len(claims), 1)
        self.assertEqual(self.rows("SELECT outcome FROM delivery_attempts"), (("started",),))
