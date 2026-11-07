from uuid import UUID

from relay_engine.domain.inbox import StorageError
from relay_engine.domain.routing_errors import RoutingErrorCode, RoutingFailure
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from tests.infrastructure.routing_fixture import RoutingFixture


class RoutingRetryTests(RoutingFixture):
    async def test_schedules_bounded_retries_when_routing_keeps_failing(self) -> None:
        """Given default policy; When failures repeat; Then retry twice and die at three."""
        failure = RoutingFailure("processor_failed")
        states = []

        for _ in range(3):
            await self.repository.fail_routing(self.message.id, failure)
            states.append(self.rows("""SELECT status, route_attempts, route_next_attempt_at_ms
                FROM incoming_events"""))
            self.now += 10_000

        self.assertEqual(states, [(("pending", 1, self.now - 30_000 + 2_000),),
                                  (("pending", 2, self.now - 20_000 + 4_000),),
                                  (("dead", 3, self.now - 20_000 + 4_000),)])
        self.assertEqual(self.rows("""SELECT origin_kind, origin_id, reason_code, state,
            created_at_ms, requeued_at_ms, requeue_count FROM dead_letters"""),
                         (("routing", self.message.id, "processor_failed", "open",
                           self.now - 10_000, None, 0),))
        identifier = self.scalar("SELECT id FROM dead_letters")
        assert isinstance(identifier, str)
        self.assertEqual(UUID(identifier).version, 4)
        self.assertEqual(await self.repository.list_due_events(self.now, 10), ())

    async def test_obeys_exact_due_time_when_jitter_and_backoff_cap_apply(self) -> None:
        """Given bounded backoff and jitter; When failing repeatedly; Then scan at exact due ms."""
        self.policy = RoutingRetryPolicy(max_attempts=5, max_delay_seconds=3)
        repository = await self.open_repository()
        self.jitter = 0.8
        observed = []

        for expected_delay in (1_600, 2_400, 2_400):
            await repository.fail_routing(self.message.id, RoutingFailure("plugin_missing"))
            due = self.now + expected_delay
            observed.append(self.scalar("SELECT route_next_attempt_at_ms FROM incoming_events"))
            self.assertEqual(await repository.list_due_events(due - 1, 10), ())
            self.assertEqual(await repository.list_due_events(due, 10), (self.message,))
            self.now = due

        self.assertEqual(observed, [1_800_000_001_723, 1_800_000_004_123, 1_800_000_006_523])

    async def test_dies_on_first_failure_when_max_attempts_is_one(self) -> None:
        """Given one allowed failure; When routing fails; Then create an immediate routing DLQ."""
        self.policy = RoutingRetryPolicy(max_attempts=1)
        repository = await self.open_repository()

        await repository.fail_routing(self.message.id, RoutingFailure("snapshot_missing"))

        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("dead", 1),))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)

    async def test_ignores_late_failure_when_event_is_terminal(self) -> None:
        """Given routed or dead state; When failure arrives late; Then leave state and DLQ alone."""
        for state in ("routed", "dead"):
            with self.subTest(state=state):
                self.sql(f"UPDATE incoming_events SET status = '{state}'")
                before = self.rows("SELECT * FROM incoming_events")

                await self.repository.fail_routing(
                    self.message.id, RoutingFailure("processor_input_kind")
                )

                self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
                self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)

    async def test_keeps_one_dlq_when_exhausted_failure_is_replayed(self) -> None:
        """Given an exhausted event; When failure is replayed; Then preserve its sole open DLQ."""
        failure = RoutingFailure("plugin_incompatible")
        for _ in range(self.policy.max_attempts):
            await self.repository.fail_routing(self.message.id, failure)
        before = self.rows("SELECT * FROM dead_letters")
        self.now += 10_000

        await self.repository.fail_routing(self.message.id, failure)

        self.assertEqual(self.rows("SELECT * FROM dead_letters"), before)
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 3)

    async def test_rejects_missing_event_when_failure_is_recorded(self) -> None:
        """Given an unknown event; When recording failure; Then expose safe integrity failure."""
        with self.assertRaises(StorageError) as failure:
            await self.repository.fail_routing(
                "missing/private", RoutingFailure("processor_failed")
            )

        self.assertEqual(failure.exception.category, "integrity")
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)

    async def test_bounds_every_category_when_evaluation_failure_is_recognized(self) -> None:
        """Given each evaluation error code; When routing fails; Then retry before exhaustion."""
        codes: tuple[RoutingErrorCode, ...] = (
            "processor_input_kind", "template_missing_field", "processor_failed",
            "plugin_missing", "plugin_incompatible", "snapshot_missing", "snapshot_incompatible",
        )
        for code in codes:
            with self.subTest(code=code):
                self.sql("""UPDATE incoming_events SET status = 'pending', route_attempts = 0,
                    last_error_code = NULL, last_error_summary = NULL""")

                await self.repository.fail_routing(self.message.id, RoutingFailure(code))

                self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                                 (("pending", 1),))
                self.assertEqual(self.scalar("SELECT last_error_code FROM incoming_events"), code)
                summary = self.scalar("SELECT last_error_summary FROM incoming_events")
                self.assertIsInstance(summary, str)
                self.assertTrue(summary)
                self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
