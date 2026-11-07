from relay_engine.domain.inbox import RoutingSnapshot, StorageError
from tests.infrastructure.routing_fixture import RoutingFixture


class RoutingSnapshotReadTests(RoutingFixture):
    async def test_reads_stored_envelope_when_snapshot_is_valid(self) -> None:
        """Given a saved snapshot; When routing reads it; Then return the immutable envelope."""
        actual = await self.repository.read_snapshot_for_routing(self.snapshot.config_hash)

        self.assertEqual(actual, self.snapshot)

    async def test_returns_absence_when_snapshot_is_missing(self) -> None:
        """Given an unknown hash; When routing reads it; Then let the compiler classify absence."""
        actual = await self.repository.read_snapshot_for_routing("a" * 64)

        self.assertIsNone(actual)

    async def test_preserves_malformed_json_when_routing_reads_historic_snapshot(self) -> None:
        """Given malformed historic JSON; When routing reads; Then defer JSON checks to compiler."""
        self.sql("""DROP TRIGGER routing_snapshots_immutable;
            UPDATE routing_snapshots SET rules_json = '{historic malformed';""")

        actual = await self.repository.read_snapshot_for_routing(self.snapshot.config_hash)

        self.assertEqual(actual, RoutingSnapshot(self.snapshot.config_hash, "{historic malformed"))
        with self.assertRaises(StorageError) as failure:
            await self.repository.load_snapshot(self.snapshot.config_hash)
        self.assertEqual(failure.exception.category, "corrupt")

    async def test_preserves_hash_mismatch_when_routing_reads_historic_snapshot(self) -> None:
        """Given valid JSON under a wrong hash; When routing reads; Then defer hash validation."""
        self.sql("""DROP TRIGGER routing_snapshots_immutable;
            UPDATE routing_snapshots SET config_hash = 'historic-private-hash';""")

        actual = await self.repository.read_snapshot_for_routing("historic-private-hash")

        self.assertEqual(actual, RoutingSnapshot("historic-private-hash", self.snapshot.rules_json))
        with self.assertRaises(StorageError) as failure:
            await self.repository.load_snapshot("historic-private-hash")
        self.assertEqual(failure.exception.category, "corrupt")

    async def test_propagates_storage_error_when_snapshot_select_fails(self) -> None:
        """Given an unavailable snapshot table; When reading; Then do not mask SQL as absence."""
        self.sql("ALTER TABLE routing_snapshots RENAME TO private_historic_snapshots")

        with self.assertRaises(StorageError) as failure:
            await self.repository.read_snapshot_for_routing(self.snapshot.config_hash)

        self.assertEqual(failure.exception.category, "database")
        self.assertNotIn("private", str(failure.exception))
