from relay_engine.infrastructure.sqlite_maintenance import open_maintenance_repository
from relay_engine.infrastructure.sqlite_retention import _SqliteRetention
from tests.infrastructure.dlq_fixture import DlqFixture


class OperationsRetentionFixture(DlqFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sql("""UPDATE incoming_events SET routed_at_ms=100;
            UPDATE deliveries SET completed_at_ms=100;
            UPDATE dead_letters SET state='requeued', requeued_at_ms=created_at_ms+1,
                requeue_count=1 WHERE id='delivery-letter';""")
        self.maintenance = await self.stack.enter_async_context(
            open_maintenance_repository(self.settings),
        )
        assert isinstance(self.maintenance, _SqliteRetention)
        self.session = self.maintenance._session
        self.connection = self.session._connection

    def family_rows(self) -> tuple[tuple[tuple[str | int | None, ...], ...], ...]:
        return tuple(self.rows(f"SELECT * FROM {table} ORDER BY 1") for table in (
            "incoming_events", "deliveries", "delivery_attempts", "dead_letters",
            "source_state", "routing_snapshots",
        ))

    def add_empty_families(self, count: int) -> None:
        self.sql(f"""WITH RECURSIVE numbers(n) AS (VALUES(1) UNION ALL
                SELECT n+1 FROM numbers WHERE n < {count})
            INSERT INTO incoming_events (id, source_id, dedup_key, received_at_ms,
                payload_json, route_config_hash, status, route_next_attempt_at_ms, routed_at_ms)
            SELECT printf('empty-%03d', n), 'feed', printf('empty-%03d', n), 1, '{{}}',
                '{self.snapshot.config_hash}', 'routed', 1, 10 FROM numbers;""")
