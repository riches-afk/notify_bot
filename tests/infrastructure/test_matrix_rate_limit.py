import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from traceback import format_exception
from unittest import IsolatedAsyncioTestCase

from aiohttp import web

from relay_engine.domain.errors import SendError
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.clients.matrix_fixture import MatrixFixture, request
from tests.sources.tls_fixture import tls_certificate


class RateLimitEndpoint:
    def __init__(self, body: bytes, retry_after: str | None) -> None:
        self.body = body
        self.retry_after = retry_after
        self.requests = 0

    async def handle(self, request: web.Request) -> web.Response:
        self.requests += 1
        headers = {} if self.retry_after is None else {"Retry-After": self.retry_after}
        return web.Response(status=429, body=self.body, headers=headers,
                            content_type="application/json")


@asynccontextmanager
async def rate_limited_client(
    body: bytes, retry_after: str | None = None,
) -> AsyncIterator[tuple[RateLimitEndpoint, GuardedMatrixClient]]:
    with tls_certificate(prefix="matrix-rate-limit-") as tls:
        endpoint = RateLimitEndpoint(body, retry_after)
        app = web.Application()
        app.router.add_get("/_matrix/client/v3/account/whoami", endpoint.handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls.server_context)
            await site.start()
            connection = MatrixConnection(
                f"https://127.0.0.1:{runner.addresses[0][1]}", "@sender:fixture.invalid",
                "SENDER", "private-rate-limit-token", "k" * 32,
            )
            async with GuardedMatrixClient(
                MatrixTransportConfig(connection, 2, tls.client_context),
                MatrixTransportPolicy("!room:fixture.invalid"),
            ) as client:
                yield endpoint, client
        finally:
            await runner.cleanup()


class MatrixRateLimitTests(IsolatedAsyncioTestCase):
    async def test_preserves_hint_when_body_has_nonnegative_integer_milliseconds(self) -> None:
        """Given standard Matrix 429 JSON; When SDK whoami runs; Then carry seconds once."""
        for milliseconds, seconds in ((9000, 9.0), (0, 0.0), (1500, 1.5), (10**310, 1e307)):
            body = (f'{{"errcode":"M_LIMIT_EXCEEDED","error":"rate limited",'
                    f'"retry_after_ms":{milliseconds}}}').encode()
            async with rate_limited_client(body) as (endpoint, client):
                with self.subTest(milliseconds=milliseconds), self.assertRaises(
                    MatrixSessionError,
                ) as raised:
                    await client.whoami()
                self.assertEqual(endpoint.requests, 1)
                self.assertEqual(raised.exception.category, "rate_limited")
                self.assertEqual(raised.exception.retry_after_seconds, seconds)

    async def test_prefers_header_when_header_and_body_have_valid_hints(self) -> None:
        """Given differing HTTP and Matrix hints; When sending; Then prefer numeric seconds."""
        for header, seconds in (("12", 12.0), ("0", 0.0), ("2.5", 2.5)):
            async with rate_limited_client(b'{"retry_after_ms":9000}', header) as (
                endpoint, client,
            ):
                with self.subTest(header=header), self.assertRaises(MatrixSessionError) as raised:
                    await client.send("GET", "/_matrix/client/v3/account/whoami")
                self.assertEqual(endpoint.requests, 1)
                self.assertEqual(raised.exception.category, "rate_limited")
                self.assertEqual(raised.exception.retry_after_seconds, seconds)

    async def test_uses_body_when_header_is_invalid(self) -> None:
        """Given unusable HTTP hints; When SDK whoami runs; Then fall back to Matrix JSON."""
        for header in ("", "invalid", "-1", "NaN", "Infinity", "1e309"):
            async with rate_limited_client(b'{"retry_after_ms":9000}', header) as (
                endpoint, client,
            ):
                with self.subTest(header=header), self.assertRaises(MatrixSessionError) as raised:
                    await client.whoami()
                self.assertEqual(endpoint.requests, 1)
                self.assertEqual(raised.exception.category, "rate_limited")
                self.assertEqual(raised.exception.retry_after_seconds, 9.0)

    async def test_keeps_header_when_body_is_malformed(self) -> None:
        """Given valid HTTP hint and invalid JSON; When SDK whoami runs; Then retain the hint."""
        async with rate_limited_client(b"{invalid", "12") as (endpoint, client):
            with self.assertRaises(MatrixSessionError) as raised:
                await client.whoami()
            self.assertEqual(endpoint.requests, 1)
            self.assertEqual(raised.exception.retry_after_seconds, 12.0)

    async def test_preserves_classification_when_body_hint_is_absent_or_malformed(self) -> None:
        """Given invalid provider hints; When SDK whoami runs; Then return safe 429 with None."""
        bodies: tuple[bytes, ...] = (
            b"", b"{", b"\xff", b"[]", b"null", b"{}", b'{"retry_after_ms":null}',
        )
        values = ("-1", "true", "false", "9000.0", "1.5", '"9000"', "[]", "{}",
                  "NaN", "Infinity", "-Infinity", "1e400", "1" + "0" * 400,
                  "1" + "0" * 5000)
        bodies += tuple(f'{{"retry_after_ms":{value}}}'.encode() for value in values)
        for index, body in enumerate(bodies):
            async with rate_limited_client(body) as (endpoint, client):
                with self.subTest(index=index), self.assertRaises(MatrixSessionError) as raised:
                    await client.whoami()
                self.assertEqual(endpoint.requests, 1)
                self.assertEqual(raised.exception.category, "rate_limited")
                self.assertIsNone(raised.exception.retry_after_seconds)

    async def test_redacts_values_when_rate_limit_payload_is_rejected(self) -> None:
        """Given private invalid JSON hints; When sending; Then error/logs contain no values."""
        body = b'{"retry_after_ms":"private-hint","error":"private-provider-body"}'
        async with rate_limited_client(body, "private-header") as (endpoint, client):
            with self.assertLogs(level="DEBUG") as captured:
                with self.assertRaises(MatrixSessionError) as raised:
                    await client.whoami()
                logging.getLogger(__name__).debug("rate limit observed")
            rendered = ("\n".join(captured.output) + repr(raised.exception)
                        + "".join(format_exception(raised.exception)))
            for private in ("private-hint", "private-provider-body", "private-header",
                            client.settings.connection.homeserver,
                            client.settings.connection.access_token):
                self.assertNotIn(private, rendered)
            self.assertEqual(endpoint.requests, 1)
            self.assertEqual(raised.exception.category, "rate_limited")
            self.assertIsNone(raised.exception.retry_after_seconds)


class MatrixRateLimitFacadeTests(MatrixFixture):
    async def test_preserves_engine_hint_when_facade_converts_transport_failure(self) -> None:
        """Given an actual TLS 429 failure at the session port; When sending; Then keep seconds."""
        async with rate_limited_client(b'{"retry_after_ms":9000}') as (endpoint, client):
            with self.assertRaises(MatrixSessionError) as transport_failure:
                await client.whoami()
            self.session.failure = transport_failure.exception

            with self.assertRaises(SendError) as raised:
                await self.client.send(request())

            self.assertEqual(raised.exception.category, "rate_limited")
            self.assertEqual(raised.exception.retry_after_seconds, 9.0)
            self.assertEqual(endpoint.requests, 1)
            self.assertEqual(len(self.session.messages), 1)
