import asyncio
import socket
import ssl
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase

import httpx

from tests.sources.http_fixture import HttpResponse, ResponseGate, https_server


class HttpsFixtureTests(IsolatedAsyncioTestCase):
    async def test_returns_script_when_client_trusts_fixture_certificate(self) -> None:
        """Given synthetic HTTPS; When HTTPX uses fixture trust; Then return the script."""
        with https_server() as server:
            server.enqueue(HttpResponse(
                status=429, body=b"synthetic response",
                headers=(("Retry-After", "7"), ("X-Synthetic", "response-marker")),
            ))
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client:
                response = await client.get(
                    server.url + "/items?cursor=synthetic%20value&cursor=second",
                    headers={"X-Synthetic": "request-marker"},
                )

            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.content, b"synthetic response")
            self.assertEqual(response.headers["retry-after"], "7")
            self.assertEqual(response.headers["x-synthetic"], "response-marker")
            received = server.records.get_nowait()
            self.assertEqual(received.path, "/items")
            self.assertEqual(received.query, "cursor=synthetic%20value&cursor=second")
            self.assertEqual(received.headers["x-synthetic"], "request-marker")
            self.assertEqual(server.ssl_context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(server.ssl_context.check_hostname)

    async def test_consumes_responses_in_order_when_requests_are_sequential(self) -> None:
        """Given two scripts; When requesting twice; Then consume each script once in order."""
        with https_server() as server:
            server.enqueue(HttpResponse(status=503, body=b"first"))
            server.enqueue(HttpResponse(status=200, body=b"second"))
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client:
                responses = [await client.get(server.url + path) for path in ("/first", "/second")]

            self.assertEqual([(response.status_code, response.content) for response in responses],
                             [(503, b"first"), (200, b"second")])
            self.assertEqual([server.records.get_nowait().path for _ in responses],
                             ["/first", "/second"])

    async def test_rejects_certificate_when_client_uses_default_trust(self) -> None:
        """Given a self-signed server; When using default trust; Then fail before HTTP."""
        with https_server() as server:
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                with self.assertRaises(httpx.ConnectError):
                    await client.get(server.url)

        self.assertTrue(server.records.empty())

    async def test_serves_concurrently_when_one_response_is_gated(self) -> None:
        """Given a gated request; When another arrives; Then respond without releasing the first."""
        gate = ResponseGate()
        with https_server() as server:
            server.enqueue(HttpResponse(body=b"blocked", gate=gate))
            server.enqueue(HttpResponse(body=b"free"))
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client, asyncio.TaskGroup() as tasks:
                blocked = tasks.create_task(client.get(server.url + "/blocked"))
                try:
                    self.assertTrue(await asyncio.to_thread(gate.entered.wait, 2))
                    response = await client.get(server.url + "/free")

                    self.assertEqual(response.content, b"free")
                    self.assertFalse(blocked.done())
                finally:
                    gate.release.set()
                self.assertEqual((await blocked).content, b"blocked")

    async def test_releases_handlers_when_fixture_closes_with_blocked_request(self) -> None:
        """Given a blocked handler; When closing; Then release it and remove owned resources."""
        gate = ResponseGate()
        with ExitStack() as fixtures:
            server = fixtures.enter_context(https_server())
            server.enqueue(HttpResponse(gate=gate))
            directory = server.certificate_path.parent
            self.assertTrue(server.certificate_path.is_file())
            self.assertTrue((directory / "key.pem").is_file())
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client, asyncio.TaskGroup() as tasks:
                request = tasks.create_task(client.get(server.url))
                self.assertTrue(await asyncio.to_thread(gate.entered.wait, 2))

                fixtures.close()
                response = await request

            self.assertEqual(response.content, b"synthetic response")
            self.assertTrue(gate.finished.is_set())
            self.assertFalse(server.thread.is_alive())
            self.assertEqual(server.socket.fileno(), -1)
            self.assertFalse(directory.exists())

    async def test_drains_handler_when_client_request_is_cancelled(self) -> None:
        """Given a gated request; When cancelling it; Then cleanup drains the handler."""
        gate = ResponseGate()
        with ExitStack() as fixtures:
            server = fixtures.enter_context(https_server())
            server.enqueue(HttpResponse(gate=gate))
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client, asyncio.TaskGroup() as tasks:
                request = tasks.create_task(client.get(server.url))
                self.assertTrue(await asyncio.to_thread(gate.entered.wait, 2))

                request.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await request
                fixtures.close()

            self.assertTrue(gate.finished.is_set())
            self.assertFalse(server.thread.is_alive())
            self.assertEqual(server.socket.fileno(), -1)

    async def test_reports_failure_when_response_gate_expires(self) -> None:
        """Given an unreleased zero-budget gate; When requested; Then fail visibly after drain."""
        gate = ResponseGate(timeout_seconds=0)
        with (
            self.assertRaisesRegex(AssertionError, "response gate timed out"),
            https_server() as server,
        ):
            server.enqueue(HttpResponse(gate=gate))
            async with httpx.AsyncClient(
                verify=server.ssl_context, trust_env=False, timeout=2,
            ) as client:
                with self.assertRaises(httpx.RemoteProtocolError):
                    await client.get(server.url)

        self.assertTrue(gate.finished.is_set())
        self.assertFalse(server.thread.is_alive())
        self.assertFalse(server.certificate_path.parent.exists())

    async def test_accepts_request_when_another_connection_stalls_tls(self) -> None:
        """Given an idle TCP peer; When a trusted client requests; Then TLS acceptance proceeds."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=b"independent handshake"))
            with socket.create_connection(("127.0.0.1", server.server_port), timeout=2):
                async with httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False, timeout=2,
                ) as client:
                    response = await client.get(server.url)

                self.assertEqual(response.content, b"independent handshake")

    def test_closes_resources_when_context_body_raises(self) -> None:
        """Given an active fixture; When its caller raises; Then retain the error and clean up."""
        with (
            self.assertRaisesRegex(LookupError, "synthetic fixture failure"),
            https_server() as server,
        ):
            raise LookupError("synthetic fixture failure")

        self.assertFalse(server.thread.is_alive())
        self.assertEqual(server.socket.fileno(), -1)
        self.assertFalse(server.certificate_path.parent.exists())
