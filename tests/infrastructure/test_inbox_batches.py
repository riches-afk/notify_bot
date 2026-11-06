from datetime import UTC, datetime
from hashlib import sha256

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, StorageError
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from tests.infrastructure.inbox_fixture import InboxFixture, event


class InboxBatchTests(InboxFixture):
    async def test_deduplicates_when_ids_repeat_in_one_source_namespace(self) -> None:
        """Given duplicate IDs; When ingesting both namespaces; Then retain one per source."""
        batch = SourceBatch(events=(event(" x "), event("x")))

        first = await self.repository.commit_batch(self.commit(batch))
        second = await self.repository.commit_batch(self.commit(batch, "other"))

        self.assertEqual((first, second), (1, 1))
        self.assertEqual(len(await self.repository.list_due_events(self.now, 10)), 2)

    async def test_advances_checkpoint_when_every_event_is_a_duplicate(self) -> None:
        """Given a committed event; When replaying with a new cursor; Then advance atomically."""
        await self.repository.commit_batch(self.commit(SourceBatch(events=(event(),))))
        batch = SourceBatch(events=(event(),), has_checkpoint=True, checkpoint={"page": 2})

        inserted = await self.repository.commit_batch(self.commit(batch))

        self.assertEqual(inserted, 0)
        self.assertEqual(await self.repository.get_checkpoint("feed"), {"page": 2})

    async def test_preserves_checkpoint_when_empty_batch_has_no_update(self) -> None:
        """Given a saved cursor; When ingesting an empty no-change batch; Then keep it."""
        await self.repository.commit_batch(self.commit(
            SourceBatch(events=(), has_checkpoint=True, checkpoint="old")
        ))

        inserted = await self.repository.commit_batch(self.commit(SourceBatch(events=())))

        self.assertEqual(inserted, 0)
        self.assertEqual(await self.repository.get_checkpoint("feed"), "old")

    async def test_stores_json_null_when_checkpoint_update_is_explicit(self) -> None:
        """Given a saved cursor; When explicitly clearing it; Then store JSON null, not absence."""
        await self.repository.commit_batch(self.commit(
            SourceBatch(events=(), has_checkpoint=True, checkpoint="old")
        ))

        await self.repository.commit_batch(self.commit(
            SourceBatch(events=(), has_checkpoint=True, checkpoint=None)
        ))

        self.assertIsNone(await self.repository.get_checkpoint("feed"))
        self.assertEqual(self.scalar("SELECT checkpoint_json FROM source_state"), "null")
        self.assertIsNone(await self.repository.get_checkpoint("unknown"))

    async def test_rejects_batch_when_external_id_is_missing_or_blank(self) -> None:
        """Given one invalid ID after a valid event; When ingesting; Then save nothing."""
        for identifier in (None, "", " \t "):
            batch = SourceBatch(
                events=(event("first"), SourceEvent(
                    external_id=identifier, content=TextContent(text="bad")
                )), has_checkpoint=True, checkpoint="advanced",
            )

            with self.subTest(identifier=identifier), self.assertRaises(ValueConstraintError):
                await self.repository.commit_batch(self.commit(batch))

            self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)
            self.assertIsNone(await self.repository.get_checkpoint("feed"))

    async def test_rejects_batch_when_nested_json_was_mutated_after_construction(self) -> None:
        """Given mutable model internals; When JSON becomes nonfinite; Then reject before SQL."""
        source_event = SourceEvent(content=JsonContent(value={"price": 1}))
        assert isinstance(source_event.content, JsonContent)
        assert isinstance(source_event.content.value, dict)
        source_event.content.value["price"] = float("nan")
        batch = SourceBatch(events=(source_event,), has_checkpoint=True, checkpoint="new")

        with self.assertRaises((ValueConstraintError, ValidationError)):
            await self.repository.commit_batch(self.commit(batch))

        self.assertIsNone(await self.repository.get_checkpoint("feed"))
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)

    async def test_rolls_back_batch_when_second_insert_fails_a_real_sql_trigger(self) -> None:
        """Given a real abort trigger; When a middle insert fails; Then preserve the old cursor."""
        await self.repository.commit_batch(self.commit(
            SourceBatch(events=(), has_checkpoint=True, checkpoint="old")
        ))
        self.sql("""CREATE TRIGGER poison BEFORE INSERT ON incoming_events
            WHEN NEW.external_id = 'poison' BEGIN
            SELECT RAISE(ABORT, 'private payload /secret/database.db'); END;""")
        batch = SourceBatch(events=(event("good"), event("poison"), event("last")),
                            has_checkpoint=True, checkpoint="new")

        with self.assertRaises(StorageError) as failure:
            await self.repository.commit_batch(self.commit(batch))

        self.assertEqual(failure.exception.category, "integrity")
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)
        self.assertEqual(await self.repository.get_checkpoint("feed"), "old")

    async def test_rolls_back_events_when_checkpoint_write_fails(self) -> None:
        """Given a cursor constraint; When writing the cursor fails; Then undo all new events."""
        self.sql("""CREATE TRIGGER reject_checkpoint BEFORE INSERT ON source_state BEGIN
            SELECT RAISE(ABORT, 'cursor rejected'); END;""")

        with self.assertRaises(StorageError):
            await self.repository.commit_batch(self.commit(SourceBatch(
                events=(event(),), has_checkpoint=True, checkpoint="new"
            )))

        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)

    async def test_rejects_unrelated_conflict_when_another_sql_unique_constraint_fails(
        self,
    ) -> None:
        """Given an extra unique index; When it fails; Then do not silently ignore the error."""
        await self.repository.commit_batch(self.commit(SourceBatch(events=(event("existing"),))))
        await self.repository.commit_batch(self.commit(SourceBatch(
            events=(), has_checkpoint=True, checkpoint="old"
        ), "other"))
        self.sql("CREATE UNIQUE INDEX extra_constraint ON incoming_events(external_id)")
        batch = SourceBatch(events=(event("new"), event("existing")),
                            has_checkpoint=True, checkpoint="advanced")

        with self.assertRaises(StorageError) as failure:
            await self.repository.commit_batch(self.commit(batch, "other"))

        self.assertEqual(failure.exception.category, "integrity")
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 1)
        self.assertEqual(await self.repository.get_checkpoint("other"), "old")

    async def test_uses_canonical_content_and_fixed_buckets_when_window_dedup_is_selected(
        self,
    ) -> None:
        """Given reordered JSON and changed metadata; When within one bucket; Then merge them."""
        self.now = 600_000
        policy = ContentWindowDedup(window_seconds=300)
        first = SourceEvent(content=JsonContent(value={"a": 1, "b": 2}), external_id="one")
        repeat = SourceEvent(content=JsonContent(value={"b": 2, "a": 1}),
                             attributes={"changed": True}, external_id="two")

        inserted = []
        for current, timestamp in ((first, 600_000), (repeat, 899_999), (repeat, 900_000)):
            self.now = timestamp
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=(current,)), self.snapshot.config_hash, policy
            )
            inserted.append(await self.repository.commit_batch(commit))

        self.assertEqual(inserted, [1, 0, 1])
        messages = await self.repository.list_due_events(self.now, 10)
        self.assertEqual(len(messages), 2)
        digest = sha256(b'{"kind":"json","value":{"a":1,"b":2}}').hexdigest()
        self.assertEqual(messages[0].dedup_key, f"content:2:{digest}")

    async def test_retains_utc_milliseconds_when_event_has_offset_timestamp(self) -> None:
        """Given an offset upstream instant; When storing; Then persist integer milliseconds."""
        timestamp = datetime.fromisoformat("2026-01-01T08:00:00.123+08:00")
        original = SourceEvent(external_id="instant", occurred_at=timestamp,
                               content=TextContent(text="at time"))

        await self.repository.commit_batch(self.commit(SourceBatch(events=(original,))))

        message, = await self.repository.list_due_events(self.now, 10)
        self.assertEqual(message.occurred_at, timestamp.astimezone(UTC))
        self.assertEqual(self.scalar("SELECT occurred_at_ms FROM incoming_events"),
                         1_767_225_600_123)
        self.assertEqual(self.scalar("SELECT received_at_ms FROM incoming_events"), self.now)
