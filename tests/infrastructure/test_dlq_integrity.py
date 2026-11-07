from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqIntegrityTests(DlqFixture):
    async def test_preserves_all_state_when_origin_update_is_rejected(self) -> None:
        """Given rejected origin updates; When requeuing; Then preserve audit and history."""
        self.sql("""CREATE TRIGGER fail_delivery BEFORE UPDATE ON deliveries
            BEGIN SELECT RAISE(ABORT, 'private-origin'); END;
            CREATE TRIGGER fail_routing BEFORE UPDATE ON incoming_events
            BEGIN SELECT RAISE(ABORT, 'private-origin'); END;""")
        before = (self.rows("SELECT * FROM incoming_events"), self.rows("SELECT * FROM deliveries"),
                  self.rows("SELECT * FROM dead_letters"),
                  self.rows("SELECT * FROM delivery_attempts"))
        async with open_dlq_admin(self.settings) as admin:

            for request in (self.routing_request, self.delivery_request):
                with self.subTest(origin=request.origin_kind), self.assertRaises(StorageError):
                    await admin.requeue(request)

        self.assertEqual((self.rows("SELECT * FROM incoming_events"),
                          self.rows("SELECT * FROM deliveries"),
                          self.rows("SELECT * FROM dead_letters"),
                          self.rows("SELECT * FROM delivery_attempts")), before)

    async def test_rolls_back_reset_when_audit_trigger_silently_ignores_update(self) -> None:
        """Given an ignored audit update; When requeuing; Then rollback the unrecorded reset."""
        self.sql("""CREATE TRIGGER ignore_audit BEFORE UPDATE ON dead_letters
            BEGIN SELECT RAISE(IGNORE); END;""")
        before = self.rows("SELECT * FROM deliveries")
        async with open_dlq_admin(self.settings) as admin:

            with self.assertRaises(StorageError) as raised:
                await admin.requeue(self.delivery_request)

        self.assertEqual(raised.exception.category, "integrity")
        self.assertEqual(self.rows("SELECT * FROM deliveries"), before)

    async def test_returns_safe_corruption_when_attempt_code_is_unknown(self) -> None:
        """Given private unknown attempt data; When showing it; Then reject without disclosure."""
        self.sql("UPDATE delivery_attempts SET error_code = 'private-code'")
        async with open_dlq_reader(self.settings) as reader:

            with self.assertRaises(StorageError) as raised:
                await reader.show_dead_letter("delivery-letter")

        self.assertEqual(raised.exception.category, "corrupt")
        self.assertNotIn("private", str(raised.exception))

    async def test_returns_safe_corruption_when_stored_status_or_outcome_is_unknown(self) -> None:
        """Given damaged closed variants; When showing a letter; Then sanitize the corruption."""
        for statement in (
            "UPDATE deliveries SET status = 'private-status' WHERE id = 'failed'",
            "UPDATE delivery_attempts SET outcome = 'private-outcome'",
        ):
            self.sql(f"PRAGMA ignore_check_constraints = ON; {statement};")
            async with open_dlq_reader(self.settings) as reader:

                with self.subTest(statement=statement), self.assertRaises(StorageError) as raised:
                    await reader.show_dead_letter("delivery-letter")

                self.assertEqual(raised.exception.category, "corrupt")
                self.assertNotIn("private", str(raised.exception))
            self.sql("UPDATE deliveries SET status = 'dead' WHERE id = 'failed'")

    async def test_reports_absent_routing_origin_when_letter_is_orphaned(self) -> None:
        """Given a deleted routing origin; When showing its letter; Then keep only safe audit."""
        self.sql("DELETE FROM incoming_events WHERE status = 'dead'")
        async with open_dlq_reader(self.settings) as reader:

            detail = await reader.show_dead_letter("routing-letter")

        assert detail is not None
        self.assertEqual(detail.summary.id, "routing-letter")
        self.assertIsNone(detail.origin_status)
        self.assertIsNone(detail.route_attempts)

    async def test_sanitizes_request_when_persisted_content_is_corrupt(self) -> None:
        """Given invalid payload JSON; When reading context; Then raise safe corruption."""
        self.sql("UPDATE deliveries SET content_json = 'private-invalid-json' WHERE id = 'failed'")
        async with open_dlq_admin(self.settings) as admin:

            with self.assertRaises(StorageError) as raised:
                await admin.read_requeue_context("delivery-letter")

        self.assertEqual(raised.exception.category, "corrupt")
        self.assertNotIn("private", str(raised.exception))

    async def test_retains_none_snapshot_when_historical_envelope_is_missing(self) -> None:
        """Given missing historical envelopes; When reading contexts; Then defer to preflight."""
        self.sql("DELETE FROM routing_snapshots")
        async with open_dlq_admin(self.settings) as admin:

            contexts = [await admin.read_requeue_context(identity)
                        for identity in ("routing-letter", "delivery-letter")]

        for context in contexts:
            assert context is not None
            self.assertEqual(context.config_hash, self.snapshot.config_hash)
            self.assertIsNone(context.snapshot)
