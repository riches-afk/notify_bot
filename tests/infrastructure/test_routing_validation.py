from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import DeliveryIntent, JsonContent
from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.infrastructure.routing_fixture import RoutingFixture, intent


class RoutingValidationTests(RoutingFixture):
    async def test_rejects_duplicate_pairs_when_intents_repeat_a_target(self) -> None:
        """Given duplicate route/target pairs; When completing; Then reject before writing."""
        with self.assertRaises(ValueConstraintError):
            await self.repository.complete_routing(
                self.message.id, (intent(), intent(text="other"))
            )

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")

    async def test_revalidates_model_when_an_intent_bypasses_construction(self) -> None:
        """Given an intent with an invalid route ID; When persisting; Then reject before SQL."""
        invalid = intent().model_copy(update={"route_id": ""})

        with self.assertRaises(ValueConstraintError):
            await self.repository.complete_routing(self.message.id, (intent(), invalid))

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)

    async def test_rejects_nonfinite_json_when_destination_was_mutated(self) -> None:
        """Given mutated destination JSON; When persisting; Then reject NaN instead of null."""
        invalid = intent()
        invalid.destination["nested"] = {"value": [float("nan")]}
        assert isinstance(self.repository, _SqliteInbox)
        traces: list[str] = []
        await self.repository._session._connection.set_trace_callback(traces.append)

        with self.assertRaises(ValueConstraintError):
            await self.repository.complete_routing(self.message.id, (invalid,))

        self.assertFalse(any("BEGIN" in sql for sql in traces))
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)

    async def test_rejects_nonfinite_json_when_content_was_mutated(self) -> None:
        """Given mutated nested content JSON; When persisting; Then reject its invalid number."""
        invalid = DeliveryIntent(route_id="route", target_id="target", client_id="notify",
                                 destination={}, content=JsonContent(value={"value": [1]}))
        assert isinstance(invalid.content, JsonContent)
        assert isinstance(invalid.content.value, dict)
        invalid.content.value["value"] = float("inf")

        with self.assertRaises(ValueConstraintError):
            await self.repository.complete_routing(self.message.id, (invalid,))

        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries"), 0)
