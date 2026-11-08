import asyncio
import logging
import traceback
from http import HTTPStatus
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request, Response

from relay_engine.domain.polling import SourceError
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for, turn


def redirect(connection: ServerConnection, location: str) -> Response:
    response = connection.respond(HTTPStatus.TEMPORARY_REDIRECT, "redirect")
    response.headers["Location"] = location
    return response


class WsSourceRedirectTests(IsolatedAsyncioTestCase):
    async def test_subscribes_once_when_redirect_is_relative_and_same_origin(self) -> None:
        """Given a relative redirect; When opening; Then retain auth and subscribe once."""
        paths: list[tuple[str, str]] = []
        subscriptions: list[str | bytes] = []

        def hook(connection: ServerConnection, request: Request) -> Response | None:
            paths.append((request.path, request.headers["X-API-Key"]))
            return redirect(connection, "/final") if request.path == "/" else None

        async def handler(connection: ServerConnection) -> None:
            subscriptions.append(await connection.recv())
            await connection.send('{"payload":1}')
            await connection.close()

        async with asyncio.timeout(5), wss_server(handler, process_request=hook) as server:
            source = WsJsonSource(WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"subscribe": True},
                secret_headers=(("X-API-Key", "AUTH"),),
            ), RecordingSecrets({"AUTH": "private-key"}), on_rejected=lambda reason: None,
                ssl_context=server.ssl_context)
            try:
                self.assertEqual(len([batch async for batch in source.stream(None)]), 1)
                self.assertEqual(paths, [("/", "private-key"), ("/final", "private-key")])
                self.assertEqual(subscriptions, ['{"subscribe":true}'])
            finally:
                await source.aclose()

    async def test_blocks_target_before_contact_when_redirect_changes_origin(self) -> None:
        """Given hostile redirects; When opening with secrets; Then targets see no requests."""
        target_requests: list[str] = []
        location = ""
        origin_requests: list[str] = []

        def target_hook(connection: ServerConnection, request: Request) -> None:
            target_requests.append(request.path)

        def origin_hook(connection: ServerConnection, request: Request) -> Response:
            origin_requests.append(request.path)
            if request.path == "/hop":
                return redirect(connection, location)
            return redirect(connection, "/hop" if _chained else location)

        async with (
            asyncio.timeout(10),
            wss_server(ServerConnection.wait_closed, process_request=target_hook) as target,
            wss_server(ServerConnection.wait_closed, process_request=origin_hook) as origin,
        ):
            origin.ssl_context.load_verify_locations(cafile=str(target.certificate_path))
            for _chained in (False, True):
                for destination in (target.url, target.url.replace("127.0.0.1", "localhost"),
                                    target.url.replace("wss://", "ws://")):
                    location = destination + "/malicious-location-sentinel"
                    source = WsJsonSource(WebSocketExecutionSettings(
                        origin.url, "payload", "json", secret_headers=(
                            ("X-API-Key", "AUTH"), ("X-Invented-Header", "AUTH"),
                        ),
                    ), RecordingSecrets({"AUTH": "private-key-sentinel"}),
                        on_rejected=lambda reason: None, ssl_context=origin.ssl_context)
                    try:
                        with self.assertLogs(level="DEBUG") as captured:
                            with self.assertRaises(SourceError) as failure:
                                await anext(source.stream(None))
                            logging.getLogger("websockets.client").debug("outside-websocket")
                            logging.getLogger("relay.tests.app").debug("outside-app")
                        text = "".join(traceback.format_exception(failure.exception))
                        self.assertEqual(failure.exception.code, "response")
                        for sentinel in ("malicious-location-sentinel", "private-key-sentinel"):
                            self.assertNotIn(sentinel, text + "\n".join(captured.output))
                        self.assertIn("outside-websocket", "\n".join(captured.output))
                        self.assertIn("outside-app", "\n".join(captured.output))
                        self.assertEqual(target_requests, [])
                    finally:
                        await source.aclose()
            self.assertEqual(len(origin_requests), 9)

    async def test_finishes_when_redirect_chain_loops(self) -> None:
        """Given a same-origin loop; When connecting; Then finish within one open budget."""
        paths: list[str] = []

        def loop(connection: ServerConnection, request: Request) -> Response:
            paths.append(request.path)
            return redirect(connection, "/loop")

        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=loop,
        ) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", connect_timeout_seconds=0.5,
            ))
            try:
                with self.assertRaises(SourceError):
                    await anext(source.stream(None))
                self.assertLessEqual(len(paths), 10)
                self.assertGreater(len(paths), 0)
            finally:
                await source.aclose()

    async def test_drains_when_cancelled_during_redirected_handshake(self) -> None:
        """Given a second handshake; When repeatedly cancelling; Then drain the connector."""
        entered = asyncio.Event()

        async def hook(connection: ServerConnection, request: Request) -> Response | None:
            if request.path == "/":
                return redirect(connection, "/pending")
            entered.set()
            await server.release.wait()
            return None

        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=hook,
        ) as server:
            source = source_for(server)
            advance = asyncio.create_task(anext(source.stream(None)))
            try:
                await entered.wait()
                for _ in range(3):
                    advance.cancel()
                    await turn()
                with self.assertRaises(asyncio.CancelledError):
                    await advance
            finally:
                server.release.set()
                await asyncio.gather(advance, return_exceptions=True)
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_uses_one_open_budget_when_same_origin_hops_are_slow(self) -> None:
        """Given individually fast hops; When their total exceeds the open budget; Then time out."""
        paths: list[str] = []

        async def hook(connection: ServerConnection, request: Request) -> Response | None:
            paths.append(request.path)
            try:
                await asyncio.wait_for(server.release.wait(), 0.035)
            except TimeoutError:
                if request.path != "/final":
                    return redirect(connection, "/hop" if request.path == "/" else "/final")
            return None

        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=hook,
        ) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", connect_timeout_seconds=0.08,
            ))
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
                self.assertGreaterEqual(len(paths), 2)
            finally:
                server.release.set()
                await source.aclose()
