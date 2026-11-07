from relay_engine.domain.inbox import StorageError
from relay_engine.domain.routing_errors import RoutingFailure
from tests.infrastructure.routing_fixture import RoutingFixture, intent


class RoutingAtomicityTests(RoutingFixture):
    async def test_rolls_back_fanout_when_the_second_insert_aborts(self) -> None:
        """Given an abort on target two; When completing; Then keep no partial decisions."""
        self.sql("""CREATE TRIGGER reject_second BEFORE INSERT ON deliveries
            WHEN NEW.target_id = 'second' BEGIN
            SELECT RAISE(ABORT, 'private payload /secret/database.db'); END;""")

        with self.assertRaises(StorageError) as failure:
            await self.repository.complete_routing(self.message.id, (intent(), intent("second")))

        self.assertEqual(failure.exception.category, "integrity")
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("pending", 0),))

    async def test_rolls_back_fanout_when_event_update_aborts(self) -> None:
        """Given a failing event update; When completing; Then undo every inserted delivery."""
        self.sql("""CREATE TRIGGER reject_event BEFORE UPDATE ON incoming_events BEGIN
            SELECT RAISE(ABORT, 'event rejected'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.complete_routing(self.message.id, (intent(), intent("second")))

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")

    async def test_propagates_unrelated_unique_constraint_when_fanout_conflicts(self) -> None:
        """Given an extra unique index; When target two conflicts; Then roll back target one."""
        self.sql("CREATE UNIQUE INDEX third_party_constraint ON deliveries(client_id)")

        with self.assertRaises(StorageError) as failure:
            await self.repository.complete_routing(self.message.id, (intent(), intent("second")))

        self.assertEqual(failure.exception.category, "integrity")
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")

    async def test_preserves_pending_retry_when_dead_letter_insert_aborts(self) -> None:
        """Given the last retry and a DLQ fault; When failing routing; Then undo death and count."""
        failure = RoutingFailure("snapshot_incompatible")
        for _ in range(self.policy.max_attempts - 1):
            await self.repository.fail_routing(self.message.id, failure)
        before = self.rows("SELECT * FROM incoming_events")
        self.sql("""CREATE TRIGGER reject_dlq BEFORE INSERT ON dead_letters BEGIN
            SELECT RAISE(ABORT, 'private snapshot /secret'); END;""")

        with self.assertRaises(StorageError) as raised:
            await self.repository.fail_routing(self.message.id, failure)

        self.assertEqual(raised.exception.category, "integrity")
        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)

    async def test_rolls_back_retry_when_event_update_aborts(self) -> None:
        """Given a failing retry update; When recording failure; Then keep its prior count."""
        before = self.rows("SELECT * FROM incoming_events")
        self.sql("""CREATE TRIGGER reject_retry BEFORE UPDATE ON incoming_events BEGIN
            SELECT RAISE(ABORT, 'retry rejected'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.fail_routing(self.message.id, RoutingFailure("processor_failed"))

        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
