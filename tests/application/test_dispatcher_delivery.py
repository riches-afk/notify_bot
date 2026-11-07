from unittest.mock import patch

from relay_engine.contracts.client import Client
from relay_engine.domain.errors import SendError
from relay_engine.domain.repository import DeliveryClaim
from tests.application.dispatcher_fixture import DispatcherFixture


class DispatcherDeliveryTests(DispatcherFixture):
    async def test_finishes_siblings_independently_when_one_client_keeps_failing(self) -> None:
        """Given two routed targets; When B fails six times; Then A sends once and B dies."""
        await self.seed()
        repository, runtime = await self.resources()
        self.factory.clients[1].send_error = SendError("unknown")
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 2)
        self.assertEqual(len(self.factory.clients[0].sent), 1)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "succeeded")
        for _ in range(5):
            self.now += 100_000
            self.assertEqual(await dispatcher.run_once(), 1)
        self.assertEqual(await dispatcher.run_once(), 0)
        self.assertEqual(len(self.factory.clients[0].sent), 1)
        self.assertEqual(len(self.factory.clients[1].sent), 6)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='second'"),
                         "dead")
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)

    async def test_rejects_without_attempt_when_destination_preflight_is_permanent(self) -> None:
        """Given invalid A and valid B; When dispatching; Then only B creates an attempt."""
        await self.seed()
        repository, runtime = await self.resources()
        self.factory.clients[0].validation_error = SendError(
            "permanent", code="destination_invalid",
        )
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 1)
        self.assertEqual(self.scalar("SELECT attempts FROM deliveries WHERE target_id='first'"), 0)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "dead")

    async def test_refunds_without_sending_when_stop_precedes_task_entry(self) -> None:
        """Given a just-created send task; When stop wins entry; Then refund without sending."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)
        original = dispatcher._jobs.start

        def start(claim: DeliveryClaim, client: Client) -> None:
            original(claim, client)
            dispatcher.stop()

        with patch.object(dispatcher._jobs, "start", start):
            claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(sum(len(client.sent) for client in self.factory.clients), 0)
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT error_code FROM delivery_attempts"),
                         "send_not_started")
        self.assertEqual(dispatcher._admission.active_ids, ())
