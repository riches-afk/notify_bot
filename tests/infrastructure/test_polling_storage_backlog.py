from relay_engine.domain.errors import SendError
from relay_engine.domain.models import SendResult, SourceBatch
from relay_engine.domain.repository import CandidateQuery
from relay_engine.domain.routing_errors import RoutingFailure
from tests.infrastructure.delivery_fixture import intent
from tests.infrastructure.inbox_fixture import event
from tests.infrastructure.polling_storage_fixture import PollingStorageFixture


class PollingStorageBacklogTests(PollingStorageFixture):
    async def test_returns_zero_when_database_has_no_work(self) -> None:
        """Given a migrated empty inbox; When counting; Then snapshots are not backlog."""
        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 0)

    async def test_counts_inputs_when_a_batch_is_committed(self) -> None:
        """Given three committed inputs; When counting; Then each pending input contributes one."""
        await self.ingest("first", "second", "third")

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 3)

    async def test_replaces_input_with_targets_when_routing_fans_out(self) -> None:
        """Given two inputs and three targets; When one fans out; Then count four work items."""
        first, _second = await self.ingest("first", "second")

        await self.storage.inbox.complete_routing(
            first.id, (intent("one"), intent("two"), intent("three")),
        )

        self.assertEqual(await self.storage.inbox.count_backlog(), 4)

    async def test_removes_input_when_routing_has_no_targets(self) -> None:
        """Given one pending input; When routing has no match; Then no work remains."""
        message, = await self.ingest("unmatched")

        await self.storage.inbox.complete_routing(message.id, ())

        self.assertEqual(await self.storage.inbox.count_backlog(), 0)

    async def test_counts_input_when_routing_retry_is_not_due(self) -> None:
        """Given a future routing retry; When counting; Then due scans do not hide backlog."""
        message, = await self.ingest("retry")
        self.jitter = 0.8
        await self.storage.inbox.fail_routing(message.id, RoutingFailure("processor_failed"))

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 1)
        self.assertEqual(await self.storage.inbox.list_due_events(self.now, 1000), ())
        self.assertEqual(self.rows("SELECT route_next_attempt_at_ms FROM incoming_events"),
                         ((self.now + 5600,),))

    async def test_excludes_route_dead_when_open_dlq_retains_its_origin(self) -> None:
        """Given an exhausted routing input in open DLQ; When counting; Then it is terminal."""
        message, = await self.ingest("dead")
        for _ in range(self.routing_policy.max_attempts):
            await self.storage.inbox.fail_routing(message.id, RoutingFailure("processor_failed"))

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 0)
        self.assertEqual(self.rows("SELECT status FROM incoming_events"), (("dead",),))
        self.assertEqual(self.rows("SELECT origin_kind, state FROM dead_letters"),
                         (("routing", "open"),))

    async def test_counts_outstanding_states_when_schedules_and_leases_are_in_future(self) -> None:
        """Given all delivery states; When counting; Then include future work and expired sends."""
        message, = await self.ingest("states")
        targets = ("pending", "future", "retry", "active", "expired", "success", "dead")
        await self.storage.inbox.complete_routing(
            message.id, tuple(intent(name) for name in targets),
        )
        await self.storage.deliveries.finish_failure(
            await self.claim("retry"), SendError("transient"),
        )
        await self.claim("active")
        await self.claim("expired", lease_ms=1)
        await self.storage.deliveries.finish_success(await self.claim("success"), SendResult())
        await self.storage.deliveries.finish_failure(
            await self.claim("dead"), SendError("permanent"),
        )
        self.now += 1
        self.sql(f"""UPDATE deliveries SET next_attempt_at_ms = {self.now + 500_000}
            WHERE target_id IN ('future', 'active', 'expired');""")

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 5)
        candidates = await self.storage.deliveries.list_due_candidates(
            CandidateQuery(self.now, 1000),
        )
        self.assertEqual(tuple(item.request.target_id for item in candidates), ("pending",))
        self.assertEqual(self.rows("SELECT origin_kind, state FROM dead_letters"),
                         (("delivery", "open"),))

    async def test_excludes_delivery_when_its_independent_retry_budget_is_exhausted(self) -> None:
        """Given a three-attempt policy; When the third send fails; Then exclude the DLQ origin."""
        message, = await self.ingest("budget")
        await self.storage.inbox.complete_routing(message.id, (intent(),))
        for attempt in (1, 2):
            await self.storage.deliveries.finish_failure(
                await self.claim("first"), SendError("transient"),
            )
            self.now += self.delivery_policy.delay_ms(attempt, self.jitter)
        last = await self.claim("first")

        await self.storage.deliveries.finish_failure(last, SendError("unknown"))

        self.assertEqual(await self.storage.inbox.count_backlog(), 0)
        self.assertEqual(self.rows("SELECT status, attempts FROM deliveries"), (("dead", 3),))
        self.assertEqual(self.rows("SELECT outcome FROM delivery_attempts ORDER BY attempt_no"),
                         (("retry",), ("retry",), ("unknown",)))
        self.assertEqual(self.rows("SELECT origin_kind, state FROM dead_letters"),
                         (("delivery", "open"),))

    async def test_counts_all_rows_when_each_backlog_table_exceeds_scan_limits(self) -> None:
        """Given over 1000 pending inputs and deliveries; When counting; Then no LIMIT truncates."""
        for batch in range(11):
            await self.storage.inbox.commit_batch(self.commit(SourceBatch(
                events=tuple(event(f"{batch}-{index}") for index in range(100)),
            )))
        message = (await self.storage.inbox.list_due_events(self.now, 1))[0]
        await self.storage.inbox.complete_routing(
            message.id, tuple(intent(str(index)) for index in range(1001)),
        )

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 2100)
