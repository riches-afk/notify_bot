import asyncio
import json

from relay_engine.domain.models import DeliveryIntent, JsonContent
from relay_engine.domain.routing_errors import RoutingFailure
from tests.infrastructure.routing_fixture import intent
from tests.infrastructure.routing_gate import RoutingGateFixture


class RoutingConcurrencyTests(RoutingGateFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sql("""CREATE TRIGGER pause_target BEFORE INSERT ON deliveries
            WHEN NEW.target_id = 'second' BEGIN SELECT test_pause(); END;""")

    async def test_serializes_snapshot_read_when_fanout_is_uncommitted(self) -> None:
        """Given blocked fanout SQL; When routing reads the snapshot; Then wait for its commit."""
        writer = asyncio.create_task(self.repository.complete_routing(
            self.message.id, (intent(), intent("second"))
        ))
        await asyncio.wait_for(self.entered.wait(), 5)
        started = asyncio.Event()

        async def read() -> None:
            started.set()
            self.assertEqual(
                await self.repository.read_snapshot_for_routing(self.snapshot.config_hash),
                self.snapshot,
            )
            self.assertEqual(await self.repository.list_due_events(self.now, 10), ())

        try:
            reader = asyncio.create_task(read())
            await started.wait()
            self.assertFalse(reader.done())
            self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        finally:
            self.release.set()

        await asyncio.wait_for(asyncio.gather(writer, reader), 5)
        commit = self.traces.index("COMMIT")
        snapshot = next(index for index, sql in enumerate(self.traces)
                        if sql.startswith("SELECT rules_json FROM routing_snapshots"))
        self.assertGreater(snapshot, commit)

    async def test_serializes_late_failure_when_completion_holds_the_session(self) -> None:
        """Given blocked completion; When failure arrives; Then see terminal state after commit."""
        writer = asyncio.create_task(self.repository.complete_routing(
            self.message.id, (intent(), intent("second"))
        ))
        await asyncio.wait_for(self.entered.wait(), 5)
        started = asyncio.Event()

        async def fail() -> None:
            started.set()
            await self.repository.fail_routing(self.message.id, RoutingFailure("processor_failed"))

        try:
            late = asyncio.create_task(fail())
            await started.wait()
            self.assertFalse(late.done())
        finally:
            self.release.set()
        await asyncio.wait_for(asyncio.gather(writer, late), 5)

        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("routed", 0),))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        boundaries = [
            sql for sql in self.traces if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"}
        ]
        self.assertEqual(boundaries, ["BEGIN IMMEDIATE", "COMMIT", "BEGIN IMMEDIATE", "COMMIT"])

    async def test_owns_intents_when_nested_json_changes_while_sql_is_queued(self) -> None:
        """Given paused SQL; When caller mutates nested intent JSON; Then save its prepared copy."""
        second = DeliveryIntent(route_id="route", target_id="second", client_id="notify",
                                destination={"nested": {"value": 1}},
                                content=JsonContent(value={"value": [1]}))
        writer = asyncio.create_task(self.repository.complete_routing(
            self.message.id, (intent(), second)
        ))
        await asyncio.wait_for(self.entered.wait(), 5)

        try:
            second.destination["nested"] = float("nan")
            assert isinstance(second.content, JsonContent)
            assert isinstance(second.content.value, dict)
            second.content.value["value"] = float("inf")
        finally:
            self.release.set()
        await asyncio.wait_for(writer, 5)

        destination, content = self.rows("""SELECT destination_json, content_json FROM deliveries
            WHERE target_id = 'second'""")[0]
        assert isinstance(destination, str)
        assert isinstance(content, str)
        self.assertEqual(json.loads(destination), {"nested": {"value": 1}})
        self.assertEqual(json.loads(content), {"kind": "json", "value": {"value": [1]}})
