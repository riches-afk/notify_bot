from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import ClaimQuery
from tests.infrastructure.delivery_fixture import DeliveryFixture


class DeliveryAtomicityTests(DeliveryFixture):
    async def test_rolls_back_claim_when_delivery_update_aborts(self) -> None:
        """Given an aborting claim update; When claiming; Then preserve state and history."""
        before = self.state()
        self.sql("""CREATE TRIGGER abort_claim BEFORE UPDATE ON deliveries BEGIN
            SELECT RAISE(ABORT, 'private payload https://secret /database'); END;""")

        with self.assertRaises(StorageError) as raised:
            await self.repository.claim_due(ClaimQuery(self.now, 100, 1000))

        self.assertEqual(raised.exception.category, "integrity")
        self.assertNotIn("private", str(raised.exception))
        self.assertNotIn("secret", repr(raised.exception))
        self.assertEqual(self.state(), before)

    async def test_rolls_back_all_claims_when_second_history_insert_aborts(self) -> None:
        """Given a second-history insert fault; When claiming two; Then roll back both claims."""
        before = self.state()
        self.sql("""CREATE TRIGGER abort_attempt BEFORE INSERT ON delivery_attempts
            WHEN (SELECT count(*) FROM delivery_attempts) > 0 BEGIN
            SELECT RAISE(ABORT, 'private attempt'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.claim_due(ClaimQuery(self.now, 100, 1000))

        self.assertEqual(self.state(), before)

    async def test_rolls_back_success_when_attempt_update_aborts(self) -> None:
        """Given a history-update fault; When finishing success; Then preserve the started claim."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_history BEFORE UPDATE ON delivery_attempts BEGIN
            SELECT RAISE(ABORT, 'private history'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.finish_success(claim, SendResult(remote_message_id="remote"))

        self.assertEqual(self.state(), before)

    async def test_rolls_back_success_history_when_delivery_update_aborts(self) -> None:
        """Given a result-update fault; When finishing success; Then undo its history update."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_result BEFORE UPDATE ON deliveries BEGIN
            SELECT RAISE(ABORT, 'private result'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.finish_success(claim, SendResult())

        self.assertEqual(self.state(), before)

    async def test_rolls_back_death_and_history_when_dlq_insert_aborts(self) -> None:
        """Given a DLQ fault; When recording permanent failure; Then undo death and history."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_dlq BEFORE INSERT ON dead_letters BEGIN
            SELECT RAISE(ABORT, 'private destination https://secret /database'); END;""")

        with self.assertRaises(StorageError) as raised:
            await self.repository.finish_failure(claim, SendError("permanent"))

        self.assertEqual(raised.exception.category, "integrity")
        self.assertNotIn("https://secret", str(raised.exception))
        self.assertEqual(self.state(), before)

    async def test_rolls_back_retry_history_when_delivery_update_aborts(self) -> None:
        """Given an aborting retry update; When recording failure; Then leave history started."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_retry BEFORE UPDATE ON deliveries BEGIN
            SELECT RAISE(ABORT, 'retry fault'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.finish_failure(claim, SendError("transient"))

        self.assertEqual(self.state(), before)

    async def test_rolls_back_recovery_when_terminal_dlq_insert_aborts(self) -> None:
        """Given an exhausted lease and DLQ fault; When recovering; Then preserve old ownership."""
        await self.claim()
        self.sql("UPDATE deliveries SET attempts=6 WHERE target_id='first'")
        self.now += 120_000
        before = self.state()
        self.sql("""CREATE TRIGGER abort_dlq BEFORE INSERT ON dead_letters BEGIN
            SELECT RAISE(ABORT, 'recovery fault'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.recover_expired_claims(self.now)

        self.assertEqual(self.state(), before)

    async def test_rolls_back_preflight_death_when_dlq_insert_aborts(self) -> None:
        """Given a preflight DLQ fault; When rejecting; Then keep pending state without history."""
        candidate = await self.candidate()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_dlq BEFORE INSERT ON dead_letters BEGIN
            SELECT RAISE(ABORT, 'preflight fault'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.reject_delivery(candidate, SendError("permanent"))

        self.assertEqual(self.state(), before)

    async def test_rolls_back_refund_when_delivery_update_aborts(self) -> None:
        """Given an unstarted-release SQL fault; When releasing; Then keep its original budget."""
        claim = await self.claim()
        before = self.state()
        self.sql("""CREATE TRIGGER abort_release BEFORE UPDATE ON deliveries BEGIN
            SELECT RAISE(ABORT, 'refund fault'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.release_unstarted(claim)

        self.assertEqual(self.state(), before)

    async def test_rolls_back_claim_budget_death_when_dlq_insert_aborts(self) -> None:
        """Given exhausted pending work and a DLQ fault; When claiming; Then undo the death."""
        self.sql("UPDATE deliveries SET attempts=6")
        before = self.state()
        self.sql("""CREATE TRIGGER abort_dlq BEFORE INSERT ON dead_letters BEGIN
            SELECT RAISE(ABORT, 'budget fault'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.claim_due(ClaimQuery(self.now, 100, 1000))

        self.assertEqual(self.state(), before)
