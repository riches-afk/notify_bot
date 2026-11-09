from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader
from tests.infrastructure.operations_retention_fixture import OperationsRetentionFixture


class OperationsRetentionTests(OperationsRetentionFixture):
    async def test_prunes_whole_family_when_terminal_history_is_old(self) -> None:
        """Given an old terminal family; When retaining; Then remove parent/children/attempts."""
        retained = (self.rows("SELECT * FROM source_state"),
                    self.rows("SELECT * FROM routing_snapshots"))
        markers = self.rows("SELECT * FROM dead_letters")
        removed = await self.maintenance.retain(1000)
        self.assertEqual(removed, 1)
        self.assertEqual(self.rows("SELECT id FROM incoming_events"), ((self.route_event.id,),))
        self.assertEqual(self.rows("SELECT * FROM deliveries"), ())
        self.assertEqual(self.rows("SELECT * FROM delivery_attempts"), ())
        self.assertEqual(self.rows("SELECT * FROM dead_letters"), markers)
        self.assertEqual((self.rows("SELECT * FROM source_state"),
                          self.rows("SELECT * FROM routing_snapshots")), retained)

    async def test_prunes_zero_child_parents_when_terminal_and_unprotected(self) -> None:
        """Given routed and dead parents without children; When retaining; Then prune both kinds."""
        self.sql("UPDATE dead_letters SET state='requeued'")
        self.add_empty_families(1)
        removed = await self.maintenance.retain(1000)
        self.assertEqual(removed, 3)
        self.assertEqual(self.rows("SELECT * FROM incoming_events"), ())

    async def test_keeps_family_when_any_child_completion_is_recent_or_missing(self) -> None:
        """Given one recent/missing completion; When retaining; Then preserve the whole family."""
        for completion in ("1000", "1001", "NULL"):
            with self.subTest(completion=completion):
                self.sql(f"UPDATE deliveries SET completed_at_ms={completion} WHERE id='sibling'")
                before = self.family_rows()
                self.assertEqual(await self.maintenance.retain(1000), 0)
                self.assertEqual(self.family_rows(), before)

    async def test_keeps_family_when_any_child_is_active(self) -> None:
        """Given one active sibling; When retaining; Then protect all siblings and their history."""
        for status in ("pending", "sending", "retry"):
            with self.subTest(status=status):
                self.sql(f"UPDATE deliveries SET status='{status}' WHERE id='sibling'")
                before = self.family_rows()
                self.assertEqual(await self.maintenance.retain(1000), 0)
                self.assertEqual(self.family_rows(), before)

    async def test_keeps_parent_when_routing_is_recent_missing_or_nonterminal(self) -> None:
        """Given ineligible parent state/time; When retaining; Then never prune its old children."""
        for update in ("routed_at_ms=1000", "routed_at_ms=NULL", "status='pending'"):
            with self.subTest(update=update):
                self.sql(f"UPDATE incoming_events SET status='routed', routed_at_ms=100, {update}")
                before = self.family_rows()
                self.assertEqual(await self.maintenance.retain(1000), 0)
                self.assertEqual(self.family_rows(), before)

    async def test_keeps_history_when_terminal_child_has_unfinished_attempt(self) -> None:
        """Given terminal child with unfinished attempt; When retaining; Then preserve family."""
        self.sql("UPDATE delivery_attempts SET finished_at_ms=NULL WHERE attempt_no=1")
        before = self.family_rows()
        self.assertEqual(await self.maintenance.retain(1000), 0)
        self.assertEqual(self.family_rows(), before)

    async def test_keeps_history_when_attempt_outcome_is_still_started(self) -> None:
        """Given a started outcome despite a finish timestamp; When retaining; Then preserve it."""
        self.sql("UPDATE delivery_attempts SET outcome='started' WHERE attempt_no=1")
        before = self.family_rows()
        self.assertEqual(await self.maintenance.retain(1000), 0)
        self.assertEqual(self.family_rows(), before)

    async def test_protects_all_siblings_when_any_delivery_has_open_dlq(self) -> None:
        """Given an open sibling DLQ; When retaining; Then keep the family and all marker rows."""
        self.sql("""UPDATE dead_letters SET origin_id='sibling', state='open'
            WHERE id='delivery-letter';""")
        before = self.family_rows()
        self.assertEqual(await self.maintenance.retain(1000), 0)
        self.assertEqual(self.family_rows(), before)

    async def test_protects_family_when_parent_has_open_routing_dlq(self) -> None:
        """Given routing DLQ on a parent with deliveries; When retaining; Then keep all children."""
        self.sql(f"""UPDATE dead_letters SET origin_id='{self.delivery_event.id}'
            WHERE id='routing-letter';""")
        removed = await self.maintenance.retain(1000)
        self.assertEqual(removed, 1)
        self.assertEqual(len(self.rows("SELECT * FROM deliveries")), 2)
        self.assertEqual(len(self.rows("SELECT * FROM delivery_attempts")), 6)

    async def test_does_not_delete_when_cutoff_predates_epoch(self) -> None:
        """Given legitimate negative cutoff; When retaining; Then return zero without failure."""
        before = self.family_rows()
        self.assertEqual(await self.maintenance.retain(-9_000_000_000_000), 0)
        self.assertEqual(self.family_rows(), before)

    async def test_bounds_parents_when_histories_exceed_a_thousand_rows(self) -> None:
        """Given 1100 attempts; When limited to one parent; Then remove its complete history."""
        self.sql("DELETE FROM delivery_attempts")
        self.seed_attempts(1100)
        self.add_empty_families(2)
        self.sql("""UPDATE incoming_events SET routed_at_ms=5
            WHERE id IN (SELECT event_id FROM deliveries)""")
        removed = await self.maintenance.retain(1000, limit=1)
        self.assertEqual(removed, 1)
        self.assertEqual(self.rows("SELECT * FROM delivery_attempts"), ())
        self.assertEqual(len(self.rows("SELECT * FROM incoming_events")), 3)

    async def test_bounds_default_batch_when_more_than_hundred_parents_are_eligible(self) -> None:
        """Given over 100 eligible families; When using default limit; Then prune 100 parents."""
        self.add_empty_families(105)
        removed = await self.maintenance.retain(1000)
        self.assertEqual(removed, 100)
        self.assertEqual(len(self.rows("SELECT * FROM incoming_events")), 7)

    async def test_rejects_invalid_limits_when_types_or_parent_bounds_are_wrong(self) -> None:
        """Given invalid batch limits; When retaining; Then reject before destructive SQL."""
        for limit in (True, False, 0, -1, 101):
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                await self.maintenance.retain(1000, limit=limit)

    async def test_rejects_boolean_cutoff_when_integer_time_is_required(self) -> None:
        """Given bool rather than time; When retaining; Then reject rather than silently pruning."""
        with self.assertRaises(ValueConstraintError):
            await self.maintenance.retain(True)

    async def test_keeps_requeued_id_noop_when_retention_pruned_its_origin(self) -> None:
        """Given a requeued marker; When origin is pruned; Then old ID remains a permanent no-op."""
        await self.maintenance.retain(1000)
        async with open_dlq_admin(self.settings) as admin:
            result = await admin.requeue(self.delivery_request)
        async with open_dlq_reader(self.settings) as reader:
            detail = await reader.show_dead_letter("delivery-letter")
        self.assertEqual(result, "already_requeued")
        assert detail is not None
        self.assertIsNone(detail.origin_status)
        self.assertEqual(detail.total_attempts, 0)

    async def assert_atomic_fault(self, table: str) -> None:
        before = self.family_rows()
        self.sql(f"""CREATE TRIGGER abort_retention BEFORE DELETE ON {table} BEGIN
            SELECT RAISE(ABORT, 'private destination /database'); END;""")
        with self.assertRaises(StorageError) as raised:
            await self.maintenance.retain(1000)
        self.assertEqual(raised.exception.category, "integrity")
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(self.family_rows(), before)

    async def test_rolls_back_when_attempt_delete_fails(self) -> None:
        """Given an attempt deletion fault; When retaining; Then preserve the whole family."""
        await self.assert_atomic_fault("delivery_attempts")

    async def test_rolls_back_when_delivery_delete_fails(self) -> None:
        """Given a child deletion fault; When retaining; Then restore already deleted attempts."""
        await self.assert_atomic_fault("deliveries")

    async def test_rolls_back_when_parent_delete_fails(self) -> None:
        """Given a parent deletion fault; When retaining; Then restore all child/history deletes."""
        await self.assert_atomic_fault("incoming_events")

    async def test_uses_open_dlq_index_when_many_families_are_scanned(self) -> None:
        """Given many families; When SQL is planned; Then protected IDs start at the state index."""
        from relay_engine.infrastructure.sqlite_retention import _CANDIDATES

        async with self.session.read() as connection, connection.execute(
            "EXPLAIN QUERY PLAN " + _CANDIDATES, (1000, 1000, 100),
        ) as cursor:
            plan = await cursor.fetchall()
        self.assertGreaterEqual(sum("ix_dead_letters_state" in str(tuple(row)) for row in plan), 2)
