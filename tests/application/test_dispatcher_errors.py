from unittest.mock import patch

from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import DeliveryClaim
from tests.application.dispatcher_fixture import DispatcherFixture


class DispatcherErrorTests(DispatcherFixture):
    async def test_propagates_without_attempt_when_preflight_has_a_plugin_bug(self) -> None:
        """Given broken destination code; When preflight runs; Then no send error is invented."""
        await self.seed()
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.validation_error = RuntimeError("preflight defect")
        dispatcher = self.dispatcher(repository, runtime)

        with self.assertRaisesRegex(RuntimeError, "preflight defect"):
            await dispatcher.run_once()

        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_propagates_without_failure_accounting_when_send_raises_raw_timeout(self) -> None:
        """Given a client TimeoutError; When sending; Then leave sending for lease recovery."""
        await self.seed()
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.send_error = TimeoutError("client bug, not dispatcher deadline")
        dispatcher = self.dispatcher(repository, runtime)

        with self.assertRaisesRegex(TimeoutError, "client bug"):
            await dispatcher.run_once()

        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts "
                                     "WHERE outcome != 'started'"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_propagates_without_send_accounting_when_success_persistence_fails(self) -> None:
        """Given a storage fault after send; When completion fails; Then never fabricate retry."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)

        async def fail(claim: DeliveryClaim, result: SendResult) -> bool:
            raise StorageError("io")

        with patch.object(repository, "finish_success", fail), self.assertRaises(StorageError):
            await dispatcher.run_once()

        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts "
                                     "WHERE outcome != 'started'"), 0)
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_rejects_instead_of_redirecting_when_current_destination_changes(self) -> None:
        """Given valid historical work; When the stable target changes; Then reject old binding."""
        await self.seed()
        changed = self.config.targets[0].model_copy(update={"destination": {"url_env": "NEW_URL"}})
        self.config = self.config.model_copy(update={"targets": (changed, self.config.targets[1])})
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(len(self.factory.clients[0].sent), 0)
        self.assertEqual(self.scalar("SELECT attempts FROM deliveries WHERE target_id='first'"), 0)
        self.assertEqual(self.scalar("SELECT last_error_code FROM deliveries "
                                     "WHERE target_id='first'"), "client_incompatible")

    async def test_rejects_unknown_clients_when_history_is_no_longer_enabled(self) -> None:
        """Given historical alpha work; When alpha is removed; Then reject rather than filter it."""
        await self.seed()
        self.config = self.config.model_copy(update={"clients": (self.config.clients[1],),
            "targets": (self.config.targets[1],)})
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(self.scalar("SELECT last_error_code FROM deliveries "
                                     "WHERE target_id='first'"), "client_unavailable")
        self.assertEqual(self.scalar("SELECT attempts FROM deliveries WHERE target_id='first'"), 0)

    async def test_rejects_old_plugin_when_current_client_identity_changes(self) -> None:
        """Given persisted plugin identity; When current plugin changes; Then never redirect."""
        await self.seed()
        first = self.config.clients[0].model_copy(update={"plugin": "replacement"})
        self.config = self.config.model_copy(update={"clients": (first, self.config.clients[1])})
        self.registry.register("clients", "replacement", self.factory)
        repository, runtime = await self.resources()
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(len(self.factory.clients[0].sent), 0)
        self.assertEqual(self.scalar("SELECT last_error_code FROM deliveries "
                                     "WHERE target_id='first'"), "client_incompatible")
