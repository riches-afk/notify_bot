from pathlib import Path

from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import CandidateQuery
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_inbox import open_inbox
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.infrastructure.delivery_fixture import DeliveryFixture, intent


class DeliveryLifecycleTests(DeliveryFixture):
    async def test_keeps_states_and_ids_when_database_is_reopened(self) -> None:
        """Given four durable states; When reopening; Then retain stable identities."""
        await self.seed((intent("third"), intent("fourth")), "extra-states")
        await self.repository.finish_success(await self.claim(), SendResult(remote_message_id="ok"))
        await self.repository.finish_failure(await self.claim("second"), SendError("transient"))
        await self.claim("third")
        before = self.state()
        versions = self.rows("SELECT * FROM schema_migrations")
        self.now += 120_000
        await self.repositories.aclose()

        self.repository = await self.open_repository()

        self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), versions)
        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))
        self.assertEqual({item.request.target_id for item in candidates}, {"second", "fourth"})
        self.assertEqual(await self.repository.recover_expired_claims(self.now), 1)
        self.now += 2000
        reclaimed = await self.claim("third")
        self.assertEqual((reclaimed.attempt_no, reclaimed.cycle_attempt_no), (2, 2))
        self.assertEqual(self.rows("SELECT id FROM deliveries ORDER BY id"),
                         tuple((row[0],) for row in before[0]))

    async def test_preserves_old_ports_and_backup_when_delivery_state_exists(self) -> None:
        """Given delivery state in WAL; When using old ports and backup; Then preserve behavior."""
        await self.repository.finish_failure(await self.claim(), SendError("transient"))
        before = self.state()
        destination = Path(self.directory) / "backup.db"

        async with open_inbox(self.settings, clock=lambda: self.now) as durable:
            self.assertEqual(await durable.get_checkpoint("feed"), {"page": 1})
            self.assertEqual(await durable.load_snapshot(self.snapshot.config_hash), self.snapshot)
            self.assertEqual(await durable.list_due_events(self.now, 10), ())
            self.assertFalse(hasattr(durable, "claim_due"))
            await durable.backup(destination)
        async with open_routing_inbox(
            self.settings, retry_policy=RoutingRetryPolicy(), clock=lambda: self.now,
        ) as routing:
            self.assertFalse(hasattr(routing, "claim_due"))
            self.assertEqual(await routing.list_due_events(self.now, 10), ())
        self.now += 2000
        async with open_delivery_inbox(
            SqliteSettings(destination), clock=lambda: self.now,
        ) as saved:
            candidates = await saved.list_due_candidates(CandidateQuery(self.now, 1000))

        self.assertEqual({item.request.delivery_id for item in candidates},
                         {row[0] for row in before[0]})
        self.assertEqual(self.state(), before)

    async def test_reports_closed_when_delivery_port_outlives_its_context(self) -> None:
        """Given an exited repository context; When reading again; Then expose safe closed state."""
        await self.repositories.aclose()

        with self.assertRaises(StorageError) as raised:
            await self.repository.list_due_candidates(CandidateQuery(self.now, 1))

        self.assertEqual(raised.exception.category, "closed")
