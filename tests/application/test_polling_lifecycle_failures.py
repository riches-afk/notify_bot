import asyncio
from unittest.mock import patch

from relay_engine.domain.inbox import StorageError
from tests.application.dispatcher_fixture import DispatchClient
from tests.application.polling_fixture import GatedScheduler, PollingFixture


class PollingFailureTests(PollingFixture):
    async def test_preserves_identity_when_backlog_storage_fails(self) -> None:
        """Given a fatal storage error; When polling; Then propagate its object after shutdown."""
        failure = StorageError("io")

        async def broken() -> int:
            raise failure

        with self.assertRaises(StorageError) as raised:
            async with self.scope() as session:
                running = await self.start(session)
                with patch.object(session.repository, "count_backlog", broken):
                    await self.scheduler.jobs[0].operation()
                    await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)

    async def test_preserves_identity_when_scheduler_start_fails(self) -> None:
        """Given a startup defect; When run starts; Then drain and raise the same object."""
        failure = RuntimeError("first-start-failure")
        before = asyncio.all_tasks()
        with (
            patch.object(self.scheduler, "start", side_effect=failure),
            self.assertRaises(RuntimeError) as raised,
        ):
            async with self.scope() as session:
                await asyncio.wait_for(session.run(), 5)

        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
        with self.assertRaises(StorageError) as closed:
            await session.repository.count_backlog()
        self.assertEqual(closed.exception.category, "closed")
        self.assertEqual(self.reports.items, [])
        self.assertIs(raised.exception, failure)

    async def test_preserves_first_fatal_when_scheduler_start_and_close_fail(self) -> None:
        """Given a startup defect; When cleanup also fails; Then retain the startup object."""
        failure = RuntimeError("first-start-failure")
        cleanup_failure = RuntimeError("later-close-failure")
        before = asyncio.all_tasks()
        original_close = GatedScheduler.aclose

        async def broken_close(scheduler: GatedScheduler) -> None:
            await original_close(scheduler)
            raise cleanup_failure

        with (
            patch.object(self.scheduler, "start", side_effect=failure),
            patch.object(GatedScheduler, "aclose", broken_close),
            self.assertRaises(RuntimeError) as raised,
        ):
            async with self.scope() as session:
                await asyncio.wait_for(session.run(), 5)

        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
        with self.assertRaises(StorageError) as closed:
            await session.repository.count_backlog()
        self.assertEqual(closed.exception.category, "closed")
        self.assertEqual(self.reports.items, [])
        self.assertIs(raised.exception, failure)

    async def test_propagates_cleanup_failure_when_scheduler_stops_normally(self) -> None:
        """Given a cleanup defect; When an otherwise normal run stops; Then raise that object."""
        failure = RuntimeError("close-failure")
        before = asyncio.all_tasks()
        original_close = GatedScheduler.aclose

        async def broken_close(scheduler: GatedScheduler) -> None:
            await original_close(scheduler)
            raise failure

        with (
            patch.object(GatedScheduler, "aclose", broken_close),
            self.assertRaises(RuntimeError) as raised,
        ):
            async with self.scope() as session:
                running = await self.start(session)

                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
        with self.assertRaises(StorageError) as closed:
            await session.repository.count_backlog()
        self.assertEqual(closed.exception.category, "closed")
        self.assertEqual(self.reports.items, [])
        self.assertIs(raised.exception, failure)

    async def test_ignores_handled_caller_error_when_direct_run_stops_normally(self) -> None:
        """Given a handled caller error; When run stops normally; Then record no fatal."""
        before = asyncio.all_tasks()
        async with self.scope() as session:
            original_start = self.scheduler.start

            def start() -> None:
                original_start()
                asyncio.get_running_loop().call_soon(session.stop)

            with patch.object(self.scheduler, "start", start):
                async with asyncio.timeout(5):
                    try:
                        raise LookupError("handled-caller-error")
                    except LookupError:
                        await session.run()

            self.assertIsNone(session._lifecycle.error)

        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
        with self.assertRaises(StorageError) as closed:
            await session.repository.count_backlog()
        self.assertEqual(closed.exception.category, "closed")

    async def test_preserves_cancellation_when_direct_run_has_handled_caller_error(self) -> None:
        """Given a handled caller error; When run is cancelled; Then retain cancellation."""
        before = asyncio.all_tasks()
        owner = asyncio.current_task()
        assert owner is not None
        async with self.scope() as session:
            original_start = self.scheduler.start

            def start() -> None:
                original_start()
                asyncio.get_running_loop().call_soon(owner.cancel)

            with patch.object(self.scheduler, "start", start):
                async with asyncio.timeout(5):
                    try:
                        raise LookupError("handled-caller-error")
                    except LookupError:
                        with self.assertRaises(asyncio.CancelledError):
                            await session.run()

            self.assertIsNone(session._lifecycle.error)

        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
        with self.assertRaises(StorageError) as closed:
            await session.repository.count_backlog()
        self.assertEqual(closed.exception.category, "closed")

    async def test_preserves_first_fatal_when_startup_reuses_handled_caller_error(self) -> None:
        """Given a handled error; When startup reuses it and cleanup fails; Then retain it."""
        failure = LookupError("shared-caller-startup-error")
        cleanup_failure = RuntimeError("later-close-failure")
        before = asyncio.all_tasks()
        original_close = GatedScheduler.aclose

        async def broken_close(scheduler: GatedScheduler) -> None:
            await original_close(scheduler)
            raise cleanup_failure

        with (
            patch.object(self.scheduler, "start", side_effect=failure),
            patch.object(GatedScheduler, "aclose", broken_close),
            self.assertRaises(LookupError) as raised,
        ):
            async with self.scope() as session:
                async with asyncio.timeout(5):
                    try:
                        raise failure
                    except LookupError:
                        await session.run()

        self.assertIs(raised.exception, failure)
        self.assertIs(session._lifecycle.error, failure)
        self.assertTrue(self.scheduler.closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_identity_when_dispatcher_encounters_client_bug(self) -> None:
        """Given a Client defect; When the Dispatcher sees it; Then stop the whole composition."""
        failure = RuntimeError("private-client-bug")
        before = asyncio.all_tasks()
        with self.assertRaises(RuntimeError) as raised:
            async with self.scope() as session:
                self.clients.clients[0].send_error = failure
                running = await self.start(session)

                await self.scheduler.jobs[0].operation()
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_first_fatal_when_scheduler_pause_has_an_unexpected_bug(self) -> None:
        """Given Source failure and broken pause; When stopping; Then retain the first failure."""
        failure = RuntimeError("first-source-defect")
        diagnostics: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def diagnose[Value](loop: asyncio.AbstractEventLoop, context: dict[str, Value]) -> None:
            diagnostics.append(str(context.get("message")))

        def broken_pause(scheduler: GatedScheduler) -> None:
            raise RuntimeError("later-pause-defect")

        loop.set_exception_handler(diagnose)
        try:
            with (
                patch.object(GatedScheduler, "pause", broken_pause),
                self.assertRaises(RuntimeError) as raised,
            ):
                async with self.scope() as session:
                    self.sources.sources[0].error = failure
                    running = await self.start(session)

                    await self.scheduler.jobs[0].operation()
                    await asyncio.wait_for(running, 5)
            self.assertIs(raised.exception, failure)
            self.assertEqual(diagnostics, [])
        finally:
            loop.set_exception_handler(previous)

    async def test_preserves_first_fatal_when_client_cleanup_also_fails(self) -> None:
        """Given a Source defect; When Client cleanup fails too; Then retain the original object."""
        failure = RuntimeError("first-source-defect")
        original_close = DispatchClient.aclose

        async def broken_close(client: DispatchClient) -> None:
            await original_close(client)
            raise RuntimeError("later-cleanup-defect")

        with (
            patch.object(DispatchClient, "aclose", broken_close),
            self.assertRaises(RuntimeError) as raised,
        ):
            async with self.scope() as session:
                self.sources.sources[0].error = failure
                running = await self.start(session)

                await self.scheduler.jobs[0].operation()
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
