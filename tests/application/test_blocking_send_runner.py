import asyncio
import gc
from concurrent.futures import Future
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import SendResult
from tests.application.blocking_fixture import BlockingOperation, turn


class BlockingSendRunnerTests(IsolatedAsyncioTestCase):
    async def test_rejects_queue_when_physical_capacity_is_full(self) -> None:
        """Given two active workers; When a third arrives; Then reject without queuing."""
        runner = ExecutorBlockingSendRunner(2)
        operations = [BlockingOperation(), BlockingOperation()]
        jobs = [asyncio.create_task(runner.run(operation)) for operation in operations]
        try:
            await asyncio.gather(*(operation.entered.wait() for operation in operations))
            extra = asyncio.create_task(runner.run(SendResult))
            jobs.append(extra)
            await turn()
            self.assertTrue(extra.done(), "overcapacity call was queued")
            with self.assertRaises(ValueConstraintError):
                await extra
        finally:
            for operation in operations:
                operation.release.set()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runner.aclose()

    async def test_drains_worker_when_caller_is_repeatedly_cancelled(self) -> None:
        """Given a physical send; When repeatedly cancelled; Then retain capacity and cancel."""
        runner = ExecutorBlockingSendRunner(1)
        operation = BlockingOperation()
        task = asyncio.create_task(runner.run(operation))
        try:
            await operation.entered.wait()
            task.cancel("original cancellation")
            await turn()
            task.cancel("later cancellation")
            await turn()
            self.assertFalse(task.done(), "cancellation abandoned a physical worker")
            with self.assertRaises(ValueConstraintError):
                await runner.run(SendResult)
        finally:
            operation.release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await task
            await runner.aclose()
        self.assertEqual(raised.exception.args, ("original cancellation",))
        self.assertEqual(operation.calls, 1)

    async def test_waits_for_worker_when_close_is_cancelled_twice(self) -> None:
        """Given accepted work; When close is cancelled; Then drain before propagating."""
        runner = ExecutorBlockingSendRunner(1)
        operation = BlockingOperation()
        job = asyncio.create_task(runner.run(operation))
        close: asyncio.Task[None] | None = None
        try:
            await operation.entered.wait()
            close = asyncio.create_task(runner.aclose())
            await turn()
            with self.assertRaises(ValueConstraintError):
                await runner.run(SendResult)
            close.cancel()
            await turn()
            close.cancel()
            await turn()
            self.assertFalse(close.done())
        finally:
            operation.release.set()
            await job
            if close is not None:
                await asyncio.gather(close, return_exceptions=True)
            await runner.aclose()
        self.assertIsNotNone(close)
        assert close is not None
        self.assertTrue(close.cancelled())

    async def test_preserves_timeout_when_worker_eventually_succeeds(self) -> None:
        """Given a logical deadline; When physical success arrives late; Then report timeout."""
        runner = ExecutorBlockingSendRunner(1)
        operation = BlockingOperation()
        deadline = asyncio.timeout(None)

        async def attempt() -> SendResult:
            async with deadline:
                return await runner.run(operation)

        task = asyncio.create_task(attempt())
        try:
            await operation.entered.wait()
            deadline.reschedule(asyncio.get_running_loop().time())
            await turn()
            await turn()
            self.assertFalse(task.done())
        finally:
            operation.release.set()
            outcome = await asyncio.gather(task, return_exceptions=True)
            await runner.aclose()
        self.assertIsInstance(outcome[0], TimeoutError)

    async def test_consumes_defect_when_worker_raises_after_cancellation(self) -> None:
        """Given a failing physical tail; When cancelled; Then consume it without loop errors."""
        runner = ExecutorBlockingSendRunner(1)
        operation = BlockingOperation(fails=True)
        loop = asyncio.get_running_loop()
        errors: list[str] = []
        previous_handler = loop.get_exception_handler()

        def handle_error(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
            errors.append(str(context.get("message")))

        loop.set_exception_handler(handle_error)
        task = asyncio.create_task(runner.run(operation))
        try:
            await operation.entered.wait()
            task.cancel()
            await turn()
            task.cancel()
            await turn()
            self.assertFalse(task.done())
        finally:
            operation.release.set()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await runner.aclose()
                del task
                gc.collect()
                await turn()
            finally:
                loop.set_exception_handler(previous_handler)
        self.assertEqual(runner._active, {})
        self.assertEqual(errors, [])

    async def test_cancels_future_when_worker_has_not_started(self) -> None:
        """Given a submitted but unstarted future; When cancelled; Then cancel physical work."""
        runner = ExecutorBlockingSendRunner(1)
        physical: Future[SendResult] = Future()
        with patch.object(runner._executor, "submit", return_value=physical) as submit:
            task = asyncio.create_task(runner.run(SendResult))
            await turn()

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertTrue(physical.cancelled())
        submit.assert_called_once()
        self.assertEqual(runner._active, {})
        await runner.aclose()


class ExecutorBlockingSendRunnerTests(IsolatedAsyncioTestCase):
    async def test_propagates_defect_when_operation_raises(self) -> None:
        """Given a buggy operation; When running it; Then expose the original defect."""
        runner = ExecutorBlockingSendRunner(1)

        def broken() -> SendResult:
            raise LookupError("synthetic defect")

        try:
            with self.assertRaises(LookupError):
                await runner.run(broken)
        finally:
            await runner.aclose()

    async def test_rejects_new_work_when_close_has_completed(self) -> None:
        """Given a closed runner; When submitting; Then reject without creating a worker."""
        runner = ExecutorBlockingSendRunner(1)
        await runner.aclose()

        with self.assertRaises(ValueConstraintError):
            await runner.run(SendResult)

        await runner.aclose()

    async def test_rejects_concurrency_when_capacity_is_invalid(self) -> None:
        """Given invalid capacity; When constructing; Then fail before executor creation."""
        for concurrency in (0, -1, True):
            with self.subTest(concurrency=concurrency), self.assertRaises(ValueConstraintError):
                ExecutorBlockingSendRunner(concurrency)
