import asyncio
from unittest.mock import patch

from relay_engine.domain.errors import SendError
from relay_engine.domain.models import JsonValue
from tests.application.dispatcher_fixture import DispatchClient
from tests.application.polling_fixture import GatedScheduler
from tests.application.streaming_fixture import StreamingFixture


class StreamingContextTests(StreamingFixture):
    async def test_preserves_falsy_fatal_when_handled_before_later_body_error(self) -> None:
        """Given a falsy stream fatal; When handled before a later body error; Then retain fatal."""

        class FalsyRuntimeError(RuntimeError):
            def __bool__(self) -> bool:
                return False

        failure = FalsyRuntimeError("stream fatal")
        later_body_error = RuntimeError("later body")
        self.iterator.steps.append(failure)

        with self.assertRaises(RuntimeError) as raised:
            async with self.scope() as session:
                try:
                    await session.run()
                except FalsyRuntimeError as caught:
                    self.assertIs(caught, failure)
                    raise later_body_error from None

        self.assertIs(raised.exception, failure)

    async def test_preserves_body_error_when_handled_caller_and_cleanup_errors_exist(self) -> None:
        """Given handled caller state; When body and cleanup fail; Then retain the body object."""
        caller = LookupError("handled")

        async def close(scheduler: GatedScheduler) -> None:
            scheduler.closed = True
            raise RuntimeError("cleanup")

        for failure in (LookupError("body"), caller, asyncio.CancelledError()):
            with self.subTest(failure=failure), patch.object(GatedScheduler, "aclose", close):
                with self.assertRaises(type(failure)) as raised:
                    try:
                        raise caller
                    except LookupError:
                        async with self.scope():
                            raise failure from None

                self.assertIs(raised.exception, failure)
        self.assertTrue(self.stream.closed)

    async def test_preserves_preflight_error_when_handled_caller_and_cleanup_errors_exist(
        self,
    ) -> None:
        """Given inherited handled state; When preflight and cleanup fail; Then retain preflight."""
        failure = SendError("permanent", code="secret_missing")

        async def invalid(client: DispatchClient, destination: dict[str, JsonValue]) -> None:
            raise failure

        async def close(client: DispatchClient) -> None:
            client.closed = True
            raise RuntimeError("cleanup")

        with (
            patch.object(DispatchClient, "validate_destination", invalid),
            patch.object(DispatchClient, "aclose", close),
            self.assertRaises(SendError) as raised,
        ):
            try:
                raise LookupError("handled")
            except LookupError:
                async with self.scope():
                    self.fail("preflight must fail")

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.path.exists())

    async def test_propagates_cleanup_error_when_context_has_handled_caller_state(self) -> None:
        """Given inherited handled state; When only cleanup fails; Then raise its own object."""
        failure = RuntimeError("cleanup only")

        async def close(client: DispatchClient) -> None:
            client.closed = True
            raise failure

        with (patch.object(DispatchClient, "aclose", close),
              self.assertRaises(RuntimeError) as raised):
            try:
                raise LookupError("handled")
            except LookupError:
                async with self.scope():
                    self.assertFalse(self.scheduler.started.is_set())

        self.assertIs(raised.exception, failure)

    async def test_preserves_cancellation_when_direct_run_has_handled_caller_state(self) -> None:
        """Given a handled caller error; When run is cancelled; Then do not adopt caller state."""
        owner = asyncio.current_task()
        assert owner is not None
        async with self.scope() as session:
            original = self.scheduler.start

            def start() -> None:
                original()
                asyncio.get_running_loop().call_soon(owner.cancel)

            with patch.object(self.scheduler, "start", start):
                try:
                    raise LookupError("handled")
                except LookupError:
                    with self.assertRaises(asyncio.CancelledError):
                        await session.run()

            self.assertIsNone(session._lifecycle.error)
