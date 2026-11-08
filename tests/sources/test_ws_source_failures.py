import asyncio
import gc
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConcurrencyError

from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for, turn


class WsSourceFailureTests(IsolatedAsyncioTestCase):
    async def test_preserves_primary_when_cleanup_also_fails(self) -> None:
        """Given reporter and close defects; When advancing; Then retain the primary object."""
        primary, cleanup = RuntimeError("primary"), RuntimeError("cleanup")
        close = ClientConnection.close

        async def fail_close(
            connection: ClientConnection, code: int = 1000, reason: str = "",
        ) -> None:
            await close(connection, code, reason)
            raise cleanup

        def reject(reason: FrameRejectionReason) -> None:
            raise primary

        async def handler(connection: ServerConnection) -> None:
            await connection.send("{invalid")
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = WsJsonSource(WebSocketExecutionSettings(server.url, "payload", "json"),
                                  RecordingSecrets(), on_rejected=reject,
                                  ssl_context=server.ssl_context)
            try:
                with (patch.object(ClientConnection, "close", fail_close),
                      self.assertRaises(RuntimeError) as failure):
                    await anext(source.stream(None))
                self.assertIs(failure.exception, primary)
            finally:
                await source.aclose()

    async def test_surfaces_cleanup_when_peer_eof_is_normal(self) -> None:
        """Given normal EOF and a cleanup defect; When iterating; Then EOF cannot hide cleanup."""
        cleanup = RuntimeError("cleanup-only")
        close = ClientConnection.close

        async def fail_close(
            connection: ClientConnection, code: int = 1000, reason: str = "",
        ) -> None:
            await close(connection, code, reason)
            raise cleanup

        async def handler(connection: ServerConnection) -> None:
            await connection.close()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            try:
                with (patch.object(ClientConnection, "close", fail_close),
                      self.assertRaises(RuntimeError) as failure):
                    await anext(source.stream(None))
                self.assertIs(failure.exception, cleanup)
            finally:
                await source.aclose()

    async def test_ignores_handled_caller_when_cleanup_alone_fails(self) -> None:
        """Given a handled caller error; When closing; Then surface only the cleanup error."""
        cleanup = RuntimeError("cleanup-only")
        close = ClientConnection.close

        async def fail_close(
            connection: ClientConnection, code: int = 1000, reason: str = "",
        ) -> None:
            await close(connection, code, reason)
            raise cleanup

        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":1}')
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            await anext(source.stream(None))
            try:
                raise LookupError("handled caller")
            except LookupError:
                with (patch.object(ClientConnection, "close", fail_close),
                      self.assertRaises(RuntimeError) as failure):
                    await source.aclose()
                self.assertIs(failure.exception, cleanup)

    async def test_completes_normally_when_caller_is_handling_an_exception(self) -> None:
        """Given a handled caller error; When streaming normally; Then never resurrect it."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":1}')

        try:
            raise LookupError("handled caller")
        except LookupError:
            async with asyncio.timeout(5), wss_server(handler) as server:
                source = source_for(server)
                try:
                    self.assertEqual(len([batch async for batch in source.stream(None)]), 1)
                finally:
                    await source.aclose()

    async def test_propagates_bugs_when_sdk_receive_raises_unexpected_errors(self) -> None:
        """Given SDK programming defects; When advancing; Then propagate their original objects."""
        for defect in (TypeError("bug"), RuntimeError("bug"), ValueError("bug"),
                       ConcurrencyError("bug")):
            async def fail_receive(
                connection: ClientConnection, failure: Exception = defect,
            ) -> str:
                raise failure

            async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
                source = source_for(server)
                try:
                    with (patch.object(ClientConnection, "recv", fail_receive),
                          self.assertRaises(type(defect)) as failure):
                        await anext(source.stream(None))
                    self.assertIs(failure.exception, defect)
                finally:
                    await source.aclose()

    async def test_collects_late_close_failure_when_cancelled_repeatedly(self) -> None:
        """Given failing cleanup; When cancelled repeatedly; Then drain without late diagnostics."""
        entered, release = asyncio.Event(), asyncio.Event()
        close = ClientConnection.close
        diagnostics: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def report[Value](loop: asyncio.AbstractEventLoop, context: dict[str, Value]) -> None:
            diagnostics.append(str(context.get("message")))

        async def fail_close(
            connection: ClientConnection, code: int = 1000, reason: str = "",
        ) -> None:
            entered.set()
            await release.wait()
            await close(connection, code, reason)
            raise RuntimeError("late cleanup")

        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":1}')
            await connection.wait_closed()

        before = asyncio.all_tasks()
        loop.set_exception_handler(report)
        try:
            async with asyncio.timeout(5), wss_server(handler) as server:
                source = source_for(server)
                await anext(source.stream(None))
                with patch.object(ClientConnection, "close", fail_close):
                    closing = asyncio.create_task(source.aclose())
                    try:
                        await entered.wait()
                        for _ in range(3):
                            closing.cancel()
                            await turn()
                            self.assertFalse(closing.done())
                        release.set()
                        with self.assertRaises(asyncio.CancelledError):
                            await closing
                    finally:
                        release.set()
                        await asyncio.gather(closing, return_exceptions=True)
                        await source.aclose()
            gc.collect()
            await turn()
            self.assertEqual(diagnostics, [])
            self.assertEqual(asyncio.all_tasks(), before)
        finally:
            loop.set_exception_handler(previous)

    async def test_normalizes_missing_secret_when_an_attempt_begins(self) -> None:
        """Given an unresolved secret; When attempting WSS; Then expose a safe request error."""
        source = WsJsonSource(WebSocketExecutionSettings(
            "wss://unused.invalid", "payload", "json", secret_headers=(("X-Auth", "MISSING"),),
        ), RecordingSecrets(), on_rejected=lambda reason: None)
        try:
            with self.assertRaises(SourceError) as failure:
                await anext(source.stream(None))
            self.assertEqual(failure.exception.code, "request")
            self.assertTrue(failure.exception.__suppress_context__)
        finally:
            await source.aclose()
