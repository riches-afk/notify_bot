import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.polling import open_polling
from relay_engine.contracts.scheduler import PollJob
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SchedulerError
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import ProcessorConfig
from tests.application.dispatcher_fixture import DispatchClient, dispatch_snapshot
from tests.application.polling_fixture import GatedScheduler, LocalSource, PollingFixture


class PollingPreflightTests(PollingFixture):
    async def test_exits_normally_when_context_is_inside_handled_caller_error(self) -> None:
        """Given a handled caller error; When the context exits normally; Then do not rethrow it."""
        before = asyncio.all_tasks()

        try:
            raise LookupError("handled-caller-error")
        except LookupError:
            async with self.scope() as session:
                running = await self.start(session)
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertIsNone(session._lifecycle.error)
        self.assertTrue(self.scheduler.closed)
        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_body_error_when_handled_caller_and_cleanup_errors_exist(self) -> None:
        """Given handled caller state; When a body error meets failed cleanup; Then retain it."""
        caller_error = LookupError("handled-caller-error")
        cleanup_error = RuntimeError("later-cleanup-error")
        original_close = GatedScheduler.aclose

        async def broken_close(scheduler: GatedScheduler) -> None:
            await original_close(scheduler)
            raise cleanup_error

        for failure in (LookupError("body-error"), caller_error, asyncio.CancelledError()):
            with (
                self.subTest(failure=failure),
                patch.object(GatedScheduler, "aclose", broken_close),
            ):
                with self.assertRaises(type(failure)) as raised:
                    try:
                        raise caller_error
                    except LookupError:
                        async with self.scope():
                            raise failure from None

                self.assertIs(raised.exception, failure)

        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_propagates_cleanup_error_when_context_has_handled_caller_error(self) -> None:
        """Given handled caller state; When only Client cleanup fails; Then raise its own error."""
        failure = RuntimeError("client-cleanup-error")
        original_close = DispatchClient.aclose

        async def broken_close(client: DispatchClient) -> None:
            await original_close(client)
            raise failure

        with (
            patch.object(DispatchClient, "aclose", broken_close),
            self.assertRaises(RuntimeError) as raised,
        ):
            try:
                raise LookupError("handled-caller-error")
            except LookupError:
                async with self.scope():
                    self.assertFalse(self.scheduler.started.is_set())

        self.assertIs(raised.exception, failure)
        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_preserves_preflight_when_handled_caller_and_cleanup_errors_exist(self) -> None:
        """Given handled caller state; When preflight and cleanup fail; Then retain preflight."""
        failure = SendError("permanent", code="secret_missing")
        original_close = DispatchClient.aclose

        async def invalid(client: DispatchClient, destination: dict[str, JsonValue]) -> None:
            raise failure

        async def broken_close(client: DispatchClient) -> None:
            await original_close(client)
            raise RuntimeError("later-cleanup-error")

        with (
            patch.object(DispatchClient, "validate_destination", invalid),
            patch.object(DispatchClient, "aclose", broken_close),
            self.assertRaises(SendError) as raised,
        ):
            try:
                raise LookupError("handled-caller-error")
            except LookupError:
                async with self.scope():
                    self.fail("invalid destination must not yield")

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.path.exists())
        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_rejects_before_database_when_snapshot_differs_from_current_config(self) -> None:
        """Given a stale snapshot; When opening; Then reject without creating SQLite."""
        changed = self.parsed.config.model_copy(update={"routes": ()})
        parsed = replace(self.parsed, config=changed)

        with self.assertRaises(ConfigurationError):
            async with open_polling(
                self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
                registry=self.registry, scheduler_factory=lambda: self.scheduler,
            ):
                self.fail("mismatched configuration must not yield")

        self.assertFalse(self.path.exists())
        self.assertFalse(self.scheduler.started.is_set())

    async def test_cleans_sources_when_destination_preflight_fails(self) -> None:
        """Given rejected current destinations; When opening; Then close every owned adapter."""
        failure = SendError("permanent", code="secret_missing")

        async def invalid(client: DispatchClient, destination: dict[str, JsonValue]) -> None:
            raise failure

        with (
            patch.object(DispatchClient, "validate_destination", invalid),
            self.assertRaises(SendError) as raised,
        ):
            async with open_polling(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                registry=self.registry, scheduler_factory=lambda: self.scheduler,
            ):
                self.fail("invalid destination must not yield")

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.path.exists())
        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_rejects_before_database_when_stored_snapshot_bytes_are_invalid(self) -> None:
        """Given invalid bytes with the current hash; When compiling; Then fail before SQLite."""
        self.parsed = replace(self.parsed, snapshot=RoutingSnapshot(
            self.parsed.snapshot.config_hash, "{}",
        ))

        with self.assertRaises(RoutingError):
            async with self.scope():
                self.fail("invalid snapshot cannot yield")

        self.assertFalse(self.path.exists())
        self.assertTrue(all(source.closed for source in self.sources.sources))
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_closes_in_reverse_order_when_executable_processor_is_missing(self) -> None:
        """Given a missing Processor; When compiling; Then unwind Clients before Sources."""
        config = self.parsed.config
        config = config.model_copy(update={"routes": (config.routes[0].model_copy(update={
            "processors": (ProcessorConfig(plugin="missing"),),
        }),)})
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        closed: list[str] = []
        source_close, client_close = LocalSource.aclose, DispatchClient.aclose

        async def close_source(source: LocalSource) -> None:
            closed.append("source")
            await source_close(source)

        async def close_client(client: DispatchClient) -> None:
            closed.append("client")
            await client_close(client)

        with (
            patch.object(LocalSource, "aclose", close_source),
            patch.object(DispatchClient, "aclose", close_client),
            self.assertRaises(RoutingError),
        ):
            async with self.scope():
                self.fail("unexecutable rules cannot yield")

        self.assertEqual(closed, ["client", "source"])
        self.assertFalse(self.path.exists())

    async def test_closes_registered_scheduler_when_job_registration_fails(self) -> None:
        """Given rejected scheduler configuration; When registering; Then close it before SQLite."""
        failure = SchedulerError("job")

        def reject(scheduler: GatedScheduler, job: PollJob) -> None:
            raise failure

        with (
            patch.object(GatedScheduler, "add", reject),
            self.assertRaises(SchedulerError) as raised,
        ):
            async with self.scope():
                self.fail("invalid scheduler configuration cannot yield")

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.scheduler.close_calls, 1)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)

    async def test_rejects_before_database_when_enabled_source_has_no_factory(self) -> None:
        """Given an enabled unknown Source; When opening; Then reject rather than silently skip."""
        config = self.parsed.config
        config = config.model_copy(update={"sources": (config.sources[0].model_copy(update={
            "plugin": "missing",
        }),)})
        self.parsed = replace(self.parsed, config=config)

        with self.assertRaises(ConfigurationError):
            async with self.scope():
                self.fail("missing Source must not yield")

        self.assertFalse(self.path.exists())
        self.assertEqual(self.clients.clients, [])

    async def test_skips_construction_when_unavailable_source_is_disabled(self) -> None:
        """Given a disabled unknown Source; When opening; Then register no poll job for it."""
        config = self.parsed.config
        config = config.model_copy(update={"sources": (config.sources[0].model_copy(update={
            "plugin": "missing", "enabled": False,
        }),)})
        self.parsed = replace(self.parsed, config=config)

        async with self.scope():
            self.assertEqual(self.sources.sources, [])
            self.assertEqual(self.scheduler.jobs, [])
