import json
import sqlite3
from contextlib import closing
from pathlib import Path

from relay_engine.domain.inbox import StorageError
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.infrastructure.routing_fixture import RoutingFixture, intent


class RoutingLifecycleTests(RoutingFixture):
    async def test_keeps_decisions_when_reopened_completion_is_replayed(self) -> None:
        """Given a closed completed inbox; When replaying after reopen; Then keep original rows."""
        await self.repository.complete_routing(self.message.id, (intent(), intent("second")))
        before = self.rows("SELECT * FROM deliveries ORDER BY target_id")
        versions = self.rows("SELECT * FROM schema_migrations")
        await self.repositories.aclose()
        reopened = await self.open_repository()
        self.now += 10_000

        await reopened.complete_routing(self.message.id,
                                        (intent(text="changed"), intent("late")))

        self.assertEqual(self.rows("SELECT * FROM deliveries ORDER BY target_id"), before)
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), versions)
        self.assertEqual(await reopened.list_due_events(self.now, 10), ())
        self.assertEqual(await reopened.get_checkpoint("feed"), {"page": 1})
        self.assertEqual(await reopened.load_snapshot(self.snapshot.config_hash), self.snapshot)

    async def test_keeps_zero_intent_decision_when_reopened_with_late_targets(self) -> None:
        """Given a persisted no-match decision; When reopened and replayed; Then add no work."""
        await self.repository.complete_routing(self.message.id, ())
        await self.repositories.aclose()
        reopened = await self.open_repository()

        await reopened.complete_routing(self.message.id, (intent("late"),))

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(await reopened.list_due_events(self.now, 10), ())

    async def test_recovers_retry_count_when_pending_inbox_is_reopened(self) -> None:
        """Given two durable failures; When reopened and failed again; Then exhaust at three."""
        failure = RoutingFailure("processor_failed")
        for _ in range(2):
            await self.repository.fail_routing(self.message.id, failure)
        await self.repositories.aclose()
        reopened = await self.open_repository()

        await reopened.fail_routing(self.message.id, failure)

        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("dead", 3),))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)

    async def test_restores_routing_state_when_online_backup_is_opened(self) -> None:
        """Given committed routing in WAL; When backing up and reopening; Then restore all state."""
        await self.repository.complete_routing(self.message.id, (intent(), intent("second")))
        expected = self.rows("SELECT * FROM deliveries ORDER BY target_id")
        target = Path(self.directory) / "backup.db"

        await self.repository.backup(target)

        async with open_routing_inbox(SqliteSettings(target), retry_policy=self.policy) as restored:
            self.assertEqual(await restored.get_checkpoint("feed"), {"page": 1})
            self.assertEqual(await restored.load_snapshot(self.snapshot.config_hash), self.snapshot)
            self.assertEqual(await restored.list_due_events(self.now, 10), ())
            await restored.complete_routing(self.message.id, (intent("late"),))
        with closing(sqlite3.connect(target)) as connection:
            rows = connection.execute("SELECT * FROM deliveries ORDER BY target_id").fetchall()
        self.assertEqual(tuple(rows), expected)

    async def test_preserves_durable_api_when_phase_two_opens_routed_database(self) -> None:
        """Given Phase 3 persisted state; When opened by Phase 2; Then preserve durable behavior."""
        await self.repository.complete_routing(self.message.id, (intent(),))
        await self.repositories.aclose()

        async with open_inbox(self.settings) as durable:
            self.assertEqual(await durable.get_checkpoint("feed"), {"page": 1})
            self.assertEqual(await durable.load_snapshot(self.snapshot.config_hash), self.snapshot)
            self.assertEqual(await durable.list_due_events(self.now, 10), ())
            self.assertFalse(hasattr(durable, "complete_routing"))

    async def test_persists_owned_content_when_intent_is_changed_after_completion(self) -> None:
        """Given a saved destination; When caller mutates the intent; Then keep saved content."""
        delivery = intent()
        await self.repository.complete_routing(self.message.id, (delivery,))

        delivery.destination["chat_id"] = "changed"

        destination = self.scalar("SELECT destination_json FROM deliveries")
        content = self.scalar("SELECT content_json FROM deliveries")
        assert isinstance(destination, str)
        assert isinstance(content, str)
        self.assertEqual(json.loads(destination), {"url_env": "NOTIFY_URL", "chat_id": "first"})
        self.assertEqual(json.loads(content), {"kind": "text", "text": "rendered"})

    async def test_reports_closed_when_routing_runs_after_context_exit(self) -> None:
        """Given an exited context; When routing is called; Then fail through safe storage."""
        await self.repositories.aclose()

        with self.assertRaises(StorageError) as failure:
            await self.repository.complete_routing(self.message.id, (intent(),))

        self.assertEqual(failure.exception.category, "closed")
