from relay_engine.domain.inbox import RoutingSnapshot, StorageError
from relay_engine.domain.models import JsonContent
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from tests.infrastructure.delivery_fixture import DeliveryFixture, intent


class DeliveryValidationTests(DeliveryFixture):
    async def test_reports_corruption_when_stored_destination_or_content_is_invalid(self) -> None:
        """Given invalid stored JSON; When scanning; Then expose only safe storage corruption."""
        for column, value in (
            ("destination_json", '["private payload"]'),
            ("destination_json", '{"secret":NaN}'),
            ("content_json", '{"kind":"json","value":Infinity}'),
            ("content_json", '{"kind":"future","secret":"https://private"}'),
            ("content_json", '{private /database/path'),
        ):
            with self.subTest(column=column, value=value):
                before = self.rows("SELECT destination_json, content_json FROM deliveries "
                                   "WHERE target_id='first'")
                self.sql(f"UPDATE deliveries SET {column}='{value}' WHERE target_id='first'")

                with self.assertRaises(StorageError) as raised:
                    await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))

                self.assertEqual(raised.exception.category, "corrupt")
                self.assertNotIn("private", str(raised.exception))
                destination, content = before[0]
                self.sql(f"UPDATE deliveries SET destination_json='{destination}', "
                         f"content_json='{content}' WHERE target_id='first'")

    async def test_rolls_back_prior_claim_when_later_row_is_corrupt(self) -> None:
        """Given a corrupt later row; When claiming a batch; Then leave earlier work unclaimed."""
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE target_id='first'; UPDATE deliveries SET content_json='invalid' "
                 "WHERE target_id='second'")
        before = self.state()

        with self.assertRaises(StorageError) as raised:
            await self.repository.claim_due(ClaimQuery(self.now, 100, 1000))

        self.assertEqual(raised.exception.category, "corrupt")
        self.assertEqual(self.state(), before)

    async def test_owns_nested_requests_when_callers_mutate_a_returned_candidate(self) -> None:
        """Given nested stored JSON; When a returned request changes; Then retain persisted data."""
        nested = intent("nested").model_copy(update={
            "content": JsonContent(value={"items": [1]}), "destination": {"nested": {"value": 1}},
        })
        await self.seed((nested,), "nested-json")
        candidate = await self.candidate("nested")
        assert isinstance(candidate.request.content, JsonContent)
        assert isinstance(candidate.request.content.value, dict)

        candidate.request.destination["nested"] = float("nan")
        candidate.request.content.value["items"] = [99]

        reread = await self.candidate("nested")
        self.assertEqual(reread.request.destination, {"nested": {"value": 1}})
        self.assertEqual(reread.request.content, JsonContent(value={"items": [1]}))

    async def test_returns_raw_envelope_when_snapshot_bytes_are_invalid(self) -> None:
        """Given invalid snapshot bytes; When reading; Then leave validation to preflight."""
        self.sql("DROP TRIGGER routing_snapshots_immutable; "
                 "UPDATE routing_snapshots SET rules_json='not valid JSON'")

        snapshot = await self.repository.read_snapshot_for_delivery(self.snapshot.config_hash)

        self.assertEqual(snapshot, RoutingSnapshot(self.snapshot.config_hash, "not valid JSON"))
        self.assertIsNone(await self.repository.read_snapshot_for_delivery("f" * 64))

    async def test_reports_safe_storage_error_when_snapshot_sql_fails(self) -> None:
        """Given a broken snapshot table; When reading; Then propagate storage not send failure."""
        self.sql("DROP TABLE routing_snapshots")

        with self.assertRaises(StorageError) as raised:
            await self.repository.read_snapshot_for_delivery(self.snapshot.config_hash)

        self.assertEqual(raised.exception.category, "database")
        self.assertNotIn("routing_snapshots", str(raised.exception))
