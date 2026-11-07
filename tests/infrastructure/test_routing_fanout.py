from uuid import UUID

from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import DeliveryIntent, TextContent
from relay_engine.domain.routing_errors import RoutingFailure
from tests.infrastructure.routing_fixture import RoutingFixture, intent


class RoutingFanoutTests(RoutingFixture):
    async def test_persists_both_targets_when_routing_completes(self) -> None:
        """Given two targets; When completing; Then atomically persist pending deliveries."""
        targets = (intent(), intent("second", "other"))

        await self.repository.complete_routing(self.message.id, targets)

        self.assertEqual(self.rows("""SELECT route_id, target_id, client_id, status, attempts,
            next_attempt_at_ms, lease_until_ms, claim_token, created_at_ms, updated_at_ms
            FROM deliveries ORDER BY target_id"""), tuple(
                ("route", target.target_id, "notify", "pending", 0,
                 self.now, None, None, self.now, self.now) for target in targets
            ))
        self.assertEqual(
            self.rows("SELECT status, route_attempts, routed_at_ms FROM incoming_events"),
            (("routed", 0, self.now),),
        )
        for identifier, in self.rows("SELECT id FROM deliveries"):
            assert isinstance(identifier, str)
            self.assertEqual(UUID(identifier).version, 4)
        self.assertEqual(await self.repository.list_due_events(self.now, 10), ())

    async def test_marks_routed_when_there_are_no_intents(self) -> None:
        """Given an unmatched event; When completing zero intents; Then stop routing it."""
        await self.repository.complete_routing(self.message.id, ())

        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(await self.repository.list_due_events(self.now, 10), ())

    async def test_preserves_decision_when_late_completion_changes_targets(self) -> None:
        """Given a routed event; When late intents change; Then keep the decision."""
        await self.repository.complete_routing(self.message.id, (intent(),))
        before = self.rows("SELECT * FROM deliveries")
        self.now += 1_000

        await self.repository.complete_routing(self.message.id,
                                               (intent(text="overwrite"), intent("late")))

        self.assertEqual(self.rows("SELECT * FROM deliveries"), before)
        self.assertEqual(self.scalar("SELECT routed_at_ms FROM incoming_events"), self.now - 1_000)

    async def test_adds_nothing_when_completion_arrives_after_routing_death(self) -> None:
        """Given an exhausted event; When a late completion arrives; Then add no deliveries."""
        for _ in range(self.policy.max_attempts):
            await self.repository.fail_routing(self.message.id, RoutingFailure("processor_failed"))
        before = self.rows("SELECT * FROM incoming_events")

        await self.repository.complete_routing(self.message.id, (intent(), intent("late")))

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)

    async def test_keeps_failure_count_when_routing_succeeds_after_retry(self) -> None:
        """Given one failure; When routing succeeds; Then do not count success as failure."""
        await self.repository.fail_routing(
            self.message.id, RoutingFailure("template_missing_field")
        )

        await self.repository.complete_routing(self.message.id, (intent(),))

        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("routed", 1),))

    async def test_rejects_missing_event_when_completion_is_requested(self) -> None:
        """Given an unknown event; When completing it; Then expose safe integrity failure."""
        with self.assertRaises(StorageError) as failure:
            await self.repository.complete_routing("missing/private", (intent(),))

        self.assertEqual(failure.exception.category, "integrity")
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)

    async def test_keeps_existing_delivery_when_pending_event_has_the_same_target(self) -> None:
        """Given a saved delivery; When replaying pending routing; Then ignore its target key."""
        await self.repository.complete_routing(self.message.id, (intent(),))
        before = self.rows("SELECT * FROM deliveries")
        self.sql("UPDATE incoming_events SET status = 'pending', routed_at_ms = NULL")

        await self.repository.complete_routing(self.message.id,
                                               (intent(text="changed"), intent("second")))

        self.assertEqual(self.rows("SELECT * FROM deliveries WHERE target_id = 'first'"), before)
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 2)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")

    async def test_distinguishes_routes_when_target_identifiers_match(self) -> None:
        """Given one target ID on two routes; When completing; Then retain both decisions."""
        second = DeliveryIntent(route_id="other", target_id="first", client_id="notify",
                                destination={}, content=TextContent(text="independent"))

        await self.repository.complete_routing(self.message.id, (intent(), second))

        self.assertEqual(self.rows("SELECT route_id, target_id FROM deliveries ORDER BY route_id"),
                         (("other", "first"), ("route", "first")))
