import asyncio
import gc
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard
from tests.application.client_runtime_fixture import ClientRuntimeFixture, turn


class ClientRuntimeCancellationTests(ClientRuntimeFixture):
    async def test_emits_no_loop_diagnostics_when_cancelled_cleanup_later_fails(self) -> None:
        """Given blocked cleanup; When cancellation precedes failure; Then drain without leaks."""
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        messages: list[str] = []
        runner_drained_before_restore: list[bool] = []
        original_close = SdkLoggingGuard.close

        def handle_error[ContextValue](
            loop: asyncio.AbstractEventLoop, context: dict[str, ContextValue],
        ) -> None:
            messages.append(str(context.get("message")))

        def restore_guard(guard: SdkLoggingGuard) -> None:
            runner_drained_before_restore.append(self.factory.events[-1] == "runner:closed")
            original_close(guard)

        with patch.object(SdkLoggingGuard, "close", new=restore_guard):
            context = open_client_runtime(
                self.config, secrets=self.secrets, registry=self.registry,
            )
            await context.__aenter__()
            client = self.factory.clients[-1]
            gate = asyncio.Event()
            client.close_gate = gate
            failure = RuntimeError("synthetic-private-close")
            client.close_error = failure
            closing = asyncio.create_task(context.__aexit__(None, None, None))
            loop.set_exception_handler(handle_error)
            try:
                try:
                    await client.close_started.wait()
                    for message in ("first cancellation", "later cancellation"):
                        closing.cancel(message)
                        await turn()
                        self.assertFalse(closing.done())
                    gate.set()
                    with self.assertRaises(RuntimeError) as raised:
                        await closing
                    self.assertIs(raised.exception, failure)
                finally:
                    gate.set()
                    await asyncio.gather(closing, return_exceptions=True)
                del closing
                gc.collect()
                await turn()
                await turn()

                self.assert_released(("1", "0"))
                self.assertEqual(runner_drained_before_restore, [True])
                self.assertEqual(messages, [])
            finally:
                loop.set_exception_handler(previous_handler)

    async def test_preserves_first_cancellation_when_cleanup_succeeds(self) -> None:
        """Given successful blocked cleanup; When repeatedly cancelled; Then retain the first."""
        context = open_client_runtime(self.config, secrets=self.secrets, registry=self.registry)
        await context.__aenter__()
        client = self.factory.clients[-1]
        client.close_gate = asyncio.Event()
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await client.close_started.wait()
            await self.assert_draining(closing)
        finally:
            client.close_gate.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await closing

        self.assertEqual(raised.exception.args, ("cleanup cancellation 0",))
        self.assert_released(("1", "0"))

    async def test_preserves_internal_cancellation_when_client_close_cancels(self) -> None:
        """Given a Client cancellation; When draining cleanup; Then close all and propagate it."""
        context = open_client_runtime(self.config, secrets=self.secrets, registry=self.registry)
        await context.__aenter__()
        self.factory.clients[-1].close_error = asyncio.CancelledError("client close cancelled")

        with self.assertRaises(asyncio.CancelledError) as raised:
            await context.__aexit__(None, None, None)

        self.assertEqual(raised.exception.args, ("client close cancelled",))
        self.assert_released(("1", "0"))
