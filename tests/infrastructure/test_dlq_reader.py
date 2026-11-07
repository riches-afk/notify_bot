from dataclasses import asdict

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_dlq import open_dlq_reader
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqReaderTests(DlqFixture):
    async def test_preserves_database_when_both_origin_details_are_inspected(self) -> None:
        """Given stored schema/data; When inspecting both origins; Then mutate neither."""
        tables = ("sqlite_schema", "schema_migrations", "routing_snapshots", "source_state",
                  "incoming_events", "deliveries", "delivery_attempts", "dead_letters")
        before = tuple(self.rows(f"SELECT * FROM {table}") for table in tables)
        async with open_dlq_reader(self.settings) as reader:

            await reader.list_dead_letters(limit=50)
            await reader.show_dead_letter("routing-letter")
            await reader.show_dead_letter("delivery-letter")

        self.assertEqual(tuple(self.rows(f"SELECT * FROM {table}") for table in tables), before)

    async def test_lists_both_origins_when_states_and_timestamps_are_mixed(self) -> None:
        """Given both origins/states; When listing; Then use descending creation/id ordering."""
        self.sql("""INSERT INTO dead_letters VALUES ('z-old', 'delivery', 'absent',
            'send_unknown', 'private-error', 1, 2, 1, 'requeued');""")

        async with open_dlq_reader(self.settings) as reader:
            letters = await reader.list_dead_letters(limit=100)
            limited = await reader.list_dead_letters(limit=1)

        self.assertEqual([letter.id for letter in letters],
                         ["routing-letter", "delivery-letter", "z-old"])
        self.assertEqual(limited, letters[:1])
        self.assertEqual(letters[-1].state, "requeued")

    async def test_rejects_scan_when_limit_is_outside_explicit_bounds(self) -> None:
        """Given invalid scan sizes; When listing; Then reject without reading unbounded data."""
        async with open_dlq_reader(self.settings) as reader:
            for limit in (0, -1, 1001):
                with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                    await reader.list_dead_letters(limit=limit)

    async def test_shows_latest_hundred_when_lifetime_history_exceeds_window(self) -> None:
        """Given 150 private attempts; When showing; Then expose latest 100 safe views/count."""
        self.sql("DELETE FROM delivery_attempts")
        self.seed_attempts(150)

        async with open_dlq_reader(self.settings) as reader:
            detail = await reader.show_dead_letter("delivery-letter")

        assert detail is not None
        self.assertEqual([item.attempt_no for item in detail.attempts], list(range(150, 50, -1)))
        self.assertEqual((detail.total_attempts, detail.omitted_attempts), (150, 50))
        self.assertTrue(detail.attempts_truncated)
        self.assertEqual(detail.attempts[0].outcome, "unknown")
        self.assertEqual(detail.attempts[0].error_summary,
                         "delivery timed out; outcome is unknown")
        self.assertNotIn("private-", repr(asdict(detail)))
        self.assertEqual(detail.summary.error_summary,
                         "delivery timed out; outcome is unknown")

    async def test_shows_route_count_when_origin_has_no_attempt_history_table(self) -> None:
        """Given routing death; When showing it; Then expose route attempts and no delivery data."""
        async with open_dlq_reader(self.settings) as reader:
            detail = await reader.show_dead_letter("routing-letter")

        assert detail is not None
        self.assertEqual((detail.origin_status, detail.route_attempts), ("dead", 1))
        self.assertEqual((detail.attempts, detail.total_attempts), ((), 0))

    async def test_keeps_letter_when_polymorphic_origin_is_missing(self) -> None:
        """Given an orphan with retained history; When showing; Then report absent origin safely."""
        self.sql("DELETE FROM deliveries WHERE id = 'failed'")

        async with open_dlq_reader(self.settings) as reader:
            detail = await reader.show_dead_letter("delivery-letter")
            missing = await reader.show_dead_letter("missing")

        assert detail is not None
        self.assertIsNone(detail.origin_status)
        self.assertEqual(detail.total_attempts, 6)
        self.assertIsNone(missing)

    async def test_rejects_stored_codes_when_database_contains_unknown_private_data(self) -> None:
        """Given an unknown stored reason; When listing; Then raise only safe corruption."""
        self.sql("UPDATE dead_letters SET reason_code = 'private-unknown'")

        async with open_dlq_reader(self.settings) as reader:
            with self.assertRaises(StorageError) as raised:
                await reader.list_dead_letters(limit=50)

        self.assertEqual(raised.exception.category, "corrupt")
        self.assertNotIn("private-", str(raised.exception))
