import asyncio
import gzip
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase

import httpx

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.sources.http_fixture import HttpResponse, ResponseGate, https_server
from tests.sources.http_poll_fixture import poll_source


class HttpPollSafetyTests(IsolatedAsyncioTestCase):
    async def test_bounds_decoded_body_when_length_is_compressed_or_untrusted(self) -> None:
        """Given a decoded byte boundary; When streaming; Then enforce bytes rather than headers."""
        with https_server() as server:
            for body, headers, limit, accepted in (
                (b"[]", (), 2, True), (b"[] ", (), 2, False),
                (gzip.compress(b"[]"), (("Content-Encoding", "gzip"),), 2, True),
                (gzip.compress(b"[]" + b" " * 20000), (("Content-Encoding", "gzip"),), 8192, False),
                (b"[]" + b" " * 20000, (("Content-Length", "9999999"),), 8192, False),
            ):
                server.enqueue(HttpResponse(body=body, headers=headers))
                settings = HttpExecutionSettings(
                    server.url, "payload", "json", max_decoded_response_bytes=limit,
                )
                with self.subTest(limit=limit, headers=headers):
                    async with poll_source(server, settings) as source:
                        if accepted:
                            self.assertEqual((await source.fetch(None)).events, ())
                        else:
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                            self.assertEqual(raised.exception.code, "limit")

    async def test_resolves_only_relevant_secrets_when_each_fetch_starts(self) -> None:
        """Given rotated values; When fetching twice; Then resolve only the current header."""
        environment = {"POLL_AUTH": "first-private", "UNRELATED": "must-not-resolve"}
        with https_server() as server:
            settings = HttpExecutionSettings(
                server.url, "payload", "json", secret_headers=(("Authorization", "POLL_AUTH"),),
                literal_headers=(("Accept", "application/json"),),
            )
            source = HttpJsonPollSource(
                settings, SecretResolver(environment), client_factory=lambda: httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False,
                ),
            )
            try:
                for value in ("first-private", "rotated-private"):
                    environment["POLL_AUTH"] = value
                    server.enqueue(HttpResponse(body=b"[]"))
                    await source.fetch(None)
                    request = server.records.get_nowait()
                    self.assertEqual(request.headers["authorization"], value)
                    self.assertEqual(request.headers["accept"], "application/json")
            finally:
                await source.aclose()

    async def test_is_lazy_when_constructed_and_closed_without_fetch(self) -> None:
        """Given an SDK factory; When constructing and closing; Then never allocate an SDK."""
        def forbidden_client() -> httpx.AsyncClient:
            raise AssertionError("construction must remain lazy")

        source = HttpJsonPollSource(
            HttpExecutionSettings("https://unused.invalid", "payload", "json"),
            SecretResolver({}), client_factory=forbidden_client,
        )
        await source.aclose()
        await source.aclose()

    async def test_suppresses_owned_logs_when_debug_http_emitters_are_enabled(self) -> None:
        """Given DEBUG HTTP logs; When fetching; Then hide owned data but retain outside logs."""
        emitters = (
            "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
            "httpcore.proxy", "httpcore.socks",
        )
        levels = {name: logging.getLogger(name).level for name in emitters}
        gate = ResponseGate()
        with https_server() as server, self.assertLogs(level="DEBUG") as captured:
            for name in emitters:
                logging.getLogger(name).setLevel(logging.DEBUG)

            async def private_hook(request: httpx.Request) -> None:
                for name in emitters:
                    logging.getLogger(name).debug("private-hook %s %s", request.url,
                                                  request.headers["Authorization"])
                logging.getLogger("relay.application").debug("application-marker")

            class LoggedClient(httpx.AsyncClient):
                async def aclose(self) -> None:
                    for name in emitters:
                        logging.getLogger(name).debug("private-sdk-close")
                    await super().aclose()

            settings = HttpExecutionSettings(
                server.url + "/private-path", "payload", "json", items_path="items",
                secret_headers=(("Authorization", "POLL_AUTH"),),
                cursor_query_param="cursor", next_checkpoint_path="next",
            )
            source = HttpJsonPollSource(
                settings, SecretResolver({"POLL_AUTH": "private-auth"}),
                client_factory=lambda: LoggedClient(
                    verify=server.ssl_context, trust_env=False,
                    event_hooks={"request": [private_hook]},
                ),
            )
            try:
                server.enqueue(HttpResponse(
                    body=b'{"items":[{"payload":"private-payload"}],"next":null}', gate=gate,
                    headers=(("X-Private", "private-response-header"),),
                ))
                fetching = asyncio.create_task(source.fetch("private-cursor"))
                try:
                    self.assertTrue(await asyncio.to_thread(gate.entered.wait, 2))
                    for name in emitters:
                        logging.getLogger(name).debug("outside-http-marker")
                finally:
                    gate.release.set()
                    await fetching
            finally:
                await source.aclose()
                for name, level in levels.items():
                    logging.getLogger(name).setLevel(level)
        output = "\n".join(captured.output)
        self.assertNotIn(server.url, output)
        for marker in (
            "private-path", "private-payload", "private-response-header", "private-auth",
            "private-cursor", "private-hook", "private-sdk-close",
        ):
            self.assertNotIn(marker, output)
        self.assertEqual(output.count("outside-http-marker"), len(emitters))
        self.assertIn("application-marker", output)

    async def test_preserves_traceback_when_source_error_crosses_context_manager(self) -> None:
        """Given a domain failure; When contextlib assigns its traceback; Then preserve identity."""
        failure = SourceError("mapping")

        @asynccontextmanager
        async def context() -> AsyncIterator[None]:
            yield

        with self.assertRaises(SourceError) as raised:
            async with context():
                raise failure
        self.assertIs(raised.exception, failure)

    async def test_drains_client_close_when_repeatedly_cancelled(self) -> None:
        """Given a blocked SDK close; When repeatedly cancelled; Then finish before propagating."""
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class GatedClient(httpx.AsyncClient):
            async def aclose(self) -> None:
                started.set()
                await release.wait()
                await super().aclose()
                finished.set()

        with https_server() as server:
            server.enqueue(HttpResponse(body=b"[]"))
            source = HttpJsonPollSource(
                HttpExecutionSettings(server.url, "payload", "json"), SecretResolver({}),
                client_factory=lambda: GatedClient(verify=server.ssl_context, trust_env=False),
            )
            await source.fetch(None)
            closing = asyncio.create_task(source.aclose())
            try:
                await started.wait()
                for _ in range(3):
                    closing.cancel()
                    tick = asyncio.get_running_loop().create_future()
                    asyncio.get_running_loop().call_soon(tick.set_result, None)
                    await tick
                    self.assertFalse(closing.done())
            finally:
                release.set()
                result = await asyncio.gather(closing, return_exceptions=True)
            self.assertTrue(finished.is_set())
            self.assertIsInstance(result[0], asyncio.CancelledError)
