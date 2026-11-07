import asyncio

from relay_engine.application.delivery import open_delivery
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.errors import SendError
from relay_engine.infrastructure.registry import Registry
from tests.application.dispatcher_fixture import (
    DispatchClient,
    DispatcherFixture,
    DispatchFactory,
    UnusedSecrets,
)


class InvalidDestinationFactory(DispatchFactory):
    def create(self, config: AppriseOptions) -> DispatchClient:
        client = super().create(config)
        client.validation_error = SendError("permanent", code="secret_missing")
        return client


class DispatcherContextTests(DispatcherFixture):
    async def test_starts_no_tasks_when_public_composition_only_opens(self) -> None:
        """Given no source credentials; When opening sender scope; Then only preflight runs."""
        before = asyncio.all_tasks()
        override = DispatchSettings(global_concurrency=1)

        async with open_delivery(self.settings, config=self.config, secrets=UnusedSecrets(),
            registry=self.registry, dispatch_settings=override, clock=lambda: self.now,
        ) as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(session.dispatcher._runtime.settings, override)
            self.assertEqual([len(client.destinations) for client in self.factory.clients], [1, 1])
            self.assertEqual([len(client.sent) for client in self.factory.clients], [0, 0])

        self.assertTrue(all(client.closed for client in self.factory.clients))

    async def test_creates_no_database_when_enabled_destination_startup_is_invalid(self) -> None:
        """Given a missing destination secret; When opening scope; Then fail before DB creation."""
        factory = InvalidDestinationFactory()
        registry = Registry()
        registry.register("clients", "fake", factory)

        with self.assertRaises(SendError):
            async with open_delivery(self.settings, config=self.config, secrets=UnusedSecrets(),
                                     registry=registry):
                self.fail("invalid destination cannot yield a sender")

        self.assertFalse(self.path.exists())
        self.assertTrue(all(client.closed for client in factory.clients))

    async def test_uses_configured_retry_budget_when_no_explicit_policy_is_passed(self) -> None:
        """Given custom retry settings; When using public API; Then base delay and budget apply."""
        await self.seed()
        self.config = self.config.model_copy(update={"retry": self.config.retry.model_copy(update={
            "delivery_max_attempts": 2, "base_delay_seconds": 7, "max_delay_seconds": 9,
        })})
        async with open_delivery(self.settings, config=self.config, secrets=UnusedSecrets(),
            registry=self.registry, clock=lambda: self.now, jitter=lambda: 1.0,
        ) as session:
            self.factory.clients[1].send_error = SendError("unknown")

            claimed = await session.dispatcher.run_once()

            self.assertEqual(claimed, 2)
            self.assertEqual(self.scalar("SELECT next_attempt_at_ms FROM deliveries "
                                         "WHERE target_id='second'"), self.now + 7000)
            self.now += 7000
            self.assertEqual(await session.dispatcher.run_once(), 1)
            self.assertEqual(self.scalar("SELECT status FROM deliveries "
                                         "WHERE target_id='second'"), "dead")
            self.assertEqual(len(self.factory.clients[0].sent), 1)

    async def test_uses_explicit_retry_budget_when_policy_overrides_configuration(self) -> None:
        """Given six attempts; When overriding with one; Then unknown dies on first send."""
        await self.seed()
        async with open_delivery(self.settings, config=self.config, secrets=UnusedSecrets(),
            registry=self.registry, retry_policy=DeliveryRetryPolicy(1), clock=lambda: self.now,
        ) as session:
            for client in self.factory.clients:
                client.send_error = SendError("unknown")

            claimed = await session.dispatcher.run_once()

            self.assertEqual(claimed, 2)
            self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='dead'"), 2)
            self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 2)
