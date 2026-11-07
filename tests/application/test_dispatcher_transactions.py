import asyncio
import threading
from unittest.mock import patch

from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.infrastructure.sqlite_delivery import _SqliteDelivery
from tests.application.dispatcher_fixture import DispatcherFixture, turn


class DispatcherTransactionTests(DispatcherFixture):
    async def gated_resources(
        self, prefix: str, settings: DispatchSettings | None = None,
    ) -> tuple[DeliveryRepository, ClientRuntime]:
        await self.seed()
        repository, runtime = await self.resources(settings)
        assert isinstance(repository, _SqliteDelivery)
        self.connection = repository._session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        loop = asyncio.get_running_loop()
        armed = False

        def trace(statement: str) -> None:
            nonlocal armed
            if statement.startswith(prefix):
                armed = True
            if statement == "COMMIT" and armed:
                armed = False
                loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(10):
                    raise TimeoutError("test COMMIT barrier timed out")

        await self.connection.set_trace_callback(trace)
        return repository, runtime

    async def cancel_at_commit(self, running: asyncio.Task[int]) -> None:
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                running.cancel()
                await turn()
                self.assertFalse(running.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        finally:
            self.release.set()

    async def test_preserves_ambiguous_claim_when_queued_commit_is_cancelled(self) -> None:
        """Given queued claim COMMIT; When cancellation hides its return; Then lease recovers."""
        repository, runtime = await self.gated_resources("INSERT INTO delivery_attempts")
        dispatcher = self.dispatcher(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))

        await self.cancel_at_commit(running)

        self.assertEqual(sum(len(client.sent) for client in self.factory.clients), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='sending'"), 1)
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "started")
        self.assertEqual(dispatcher._admission.active_ids, ())
        self.now += 120_000
        self.assertEqual(await repository.recover_expired_claims(self.now), 1)

    async def test_keeps_committed_success_when_completion_commit_is_cancelled(self) -> None:
        """Given queued success COMMIT; When cancelled; Then persisted success wins."""
        repository, runtime = await self.gated_resources(
            "UPDATE deliveries SET status = 'succeeded'",
        )
        dispatcher = self.dispatcher(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))

        await self.cancel_at_commit(running)

        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "success")
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='succeeded'"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())
        self.assertEqual(dispatcher._jobs.tasks, ())

    async def test_retains_permit_when_the_send_has_finished_but_commit_is_blocked(self) -> None:
        """Given capacity one; When success COMMIT blocks; Then no second preflight starts."""
        repository, runtime = await self.gated_resources(
            "UPDATE deliveries SET status = 'succeeded'", DispatchSettings(global_concurrency=1),
        )
        dispatcher = self.dispatcher(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once())
        try:
            await asyncio.wait_for(self.entered.wait(), 5)

            self.assertEqual(sum(len(client.sent) for client in self.factory.clients), 1)
            self.assertEqual(sum(len(client.destinations) for client in self.factory.clients), 1)
            self.assertEqual(len(dispatcher._admission.active_ids), 1)
            self.assertFalse(dispatcher._admission.available)
        finally:
            self.release.set()
        self.assertEqual(await asyncio.wait_for(running, 5), 2)
