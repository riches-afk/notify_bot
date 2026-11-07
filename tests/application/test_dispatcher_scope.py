import asyncio
import logging
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.delivery import open_delivery
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.registry import Registry
from tests.application.dispatcher_fixture import (
    DispatchClient,
    DispatcherFixture,
    DispatchFactory,
    UnusedSecrets,
    turn,
)
from tests.application.test_dispatcher_physical import PhysicalClient


class PhysicalFactory(DispatchFactory):
    def __init__(self, runner: ExecutorBlockingSendRunner) -> None:
        super().__init__()
        self.runner = runner
        self.physical: PhysicalClient | None = None

    def create(self, config: AppriseOptions) -> DispatchClient:
        if not self.clients:
            client = PhysicalClient(self.runner)
            self.physical = client
            self.clients.append(client)
            return client
        return super().create(config)


class DispatcherScopeTests(DispatcherFixture):
    async def test_keeps_resources_when_scope_exit_waits_for_a_physical_tail(self) -> None:
        """Given public sender work; When context exit passes grace; Then close only after drain."""
        await self.seed()
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1_000_000} "
                 "WHERE target_id='second'")
        runner = ExecutorBlockingSendRunner(1)
        self.stack.push_async_callback(runner.aclose)
        factory = PhysicalFactory(runner)
        registry = Registry()
        registry.register("clients", "fake", factory)
        filters = tuple(logging.getLogger("apprise").filters)
        before = asyncio.all_tasks()
        scope = open_delivery(self.settings, config=self.config, secrets=UnusedSecrets(),
            registry=registry, dispatch_settings=DispatchSettings(shutdown_grace_seconds=0.001),
            clock=lambda: self.now)
        session = await scope.__aenter__()
        client = factory.physical
        assert client is not None
        self.addCleanup(client.release.set)
        running = asyncio.create_task(session.dispatcher.run_once(1))
        closing: asyncio.Task[bool | None] | None = None
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            future = next(iter(runner._active))
            original_cancel = future.cancel

            def cancel() -> bool:
                client.cancel_requested.set()
                return original_cancel()

            self.stack.enter_context(patch.object(future, "cancel", cancel))
            closing = asyncio.create_task(scope.__aexit__(None, None, None))
            await asyncio.wait_for(client.cancel_requested.wait(), 5)

            self.assertFalse(closing.done())
            self.assertFalse(client.closed)
            self.assertNotEqual(tuple(logging.getLogger("apprise").filters), filters)
            self.assertIsNotNone(await session.repository.read_snapshot_for_delivery(
                self.snapshot.config_hash,
            ))
        finally:
            client.release.set()
            if closing is None:
                await scope.__aexit__(None, None, None)
            else:
                await asyncio.wait_for(closing, 5)
            await asyncio.gather(running, return_exceptions=True)
        self.assertTrue(all(item.closed for item in factory.clients))
        self.assertEqual(tuple(logging.getLogger("apprise").filters), filters)
        with self.assertRaises(StorageError):
            await session.repository.read_snapshot_for_delivery(self.snapshot.config_hash)
        await turn()
        self.assertEqual(asyncio.all_tasks(), before)
