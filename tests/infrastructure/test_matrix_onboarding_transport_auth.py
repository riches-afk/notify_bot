import asyncio
import json
import ssl
import traceback
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_onboarding_api import (
    DiscoveryInfoResponse,
    LoginInfoResponse,
    LoginResponse,
)
from relay_engine.infrastructure.matrix_onboarding_transport import (
    MatrixOnboardingAuthClient,
    MatrixOnboardingAuthConfig,
)
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.infrastructure.test_matrix_onboarding_transport_support import onboarding_server


class MatrixOnboardingAuthTests(IsolatedAsyncioTestCase):
    @patch.dict("os.environ", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="",
                https_proxy="http://127.0.0.1:9", no_proxy="")
    async def test_uses_real_sdk_when_discovery_and_confirmed_login_succeed(self) -> None:
        """Given distinct origins; When confirming discovery; Then login at the approved one."""
        async with onboarding_server() as source, onboarding_server() as destination:
            source.resolved_origin = destination.url
            tls = source.tls
            tls.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
            certificate = destination.tls.get_ca_certs(binary_form=True)[0]
            tls.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(certificate))
            settings = MatrixOnboardingAuthConfig(source.url, "@sender:fixture.invalid",
                                                   ssl_context=tls)
            async with MatrixOnboardingAuthClient(settings) as client:
                discovery = await client.discovery_info()
                self.assertIsInstance(discovery, DiscoveryInfoResponse)
                assert isinstance(discovery, DiscoveryInfoResponse)
                client.confirm_homeserver(discovery.homeserver_url)
                information = await client.login_info()
                response = await client.login("private-password", device_name="relay")

                self.assertIsInstance(information, LoginInfoResponse)
                self.assertIsInstance(response, LoginResponse)
                self.assertEqual(client.access_token, "private-returned-token")
                self.assertIsNone(client.store)
                self.assertIsNone(client.olm)
                self.assertFalse(client.config.encryption_enabled)
                self.assertEqual([request.path for request in source.requests],
                                 ["/.well-known/matrix/client"])
                self.assertEqual([request.method for request in destination.requests],
                                 ["GET", "POST"])
                self.assertEqual(json.loads(destination.requests[-1].body), {
                    "type": "m.login.password", "identifier": {
                        "type": "m.id.user", "user": "@sender:fixture.invalid",
                    }, "password": "private-password", "initial_device_display_name": "relay",
                })
                for request in (*source.requests, *destination.requests):
                    self.assertNotIn("Authorization", request.headers)
                    self.assertNotIn("access_token", request.path)

    async def test_denies_password_when_resolved_origin_has_not_been_confirmed(self) -> None:
        """Given unconfirmed discovery; When password login is attempted; Then no HTTP occurs."""
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            with self.assertRaises(MatrixSessionError):
                await client.login("private-password")
            self.assertEqual(server.requests, [])

    async def test_omits_credentials_when_sdk_or_caller_supplies_headers(self) -> None:
        """Given ambient SDK credentials; When reading discovery/login-info; Then strip all auth."""
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            client.access_token = "private-ambient-token"
            for path in ("/.well-known/matrix/client", "/_matrix/client/v3/login"):
                await client.send("GET", path, headers={"Authorization": "private-header",
                                                       "Cookie": "private-cookie"})
            for request in server.requests:
                self.assertNotIn("Authorization", request.headers)
                self.assertNotIn("Cookie", request.headers)
                self.assertEqual(request.body, "")

    async def test_rejects_tls_when_ca_is_untrusted_or_context_is_unsafe(self) -> None:
        """Given private TLS; When roots or verification are unsafe; Then no HTTP occurs."""
        async with onboarding_server() as server:
            config = MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid")
            async with MatrixOnboardingAuthClient(config) as client:
                with self.assertRaises(MatrixSessionError):
                    await client.discovery_info()
            unsafe = ssl.create_default_context()
            unsafe.check_hostname = False
            with self.assertRaises(MatrixSessionError):
                MatrixOnboardingAuthClient(replace(config, ssl_context=unsafe))
            self.assertEqual(server.requests, [])

    async def test_attempts_once_when_server_redirects_disconnects_or_rate_limits(self) -> None:
        """Given a transport failure; When SDK discovery runs; Then no retry or redirect occurs."""
        for status, disconnect in ((307, False), (429, False), (503, False), (200, True)):
            async with onboarding_server() as server, MatrixOnboardingAuthClient(
                MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                           ssl_context=server.tls),
            ) as client:
                server.status, server.disconnect = status, disconnect
                with self.assertRaises(MatrixSessionError) as caught:
                    await client.discovery_info()
                self.assertEqual(len(server.requests), 1)
                rendered = "".join(traceback.format_exception(caught.exception))
                self.assertNotIn("private-provider-error", rendered)
                self.assertNotIn(server.url, rendered)

    async def test_denies_aliases_when_auth_paths_or_identity_differ(self) -> None:
        """Given exact identity/origin; When aliases or other APIs are used; Then deny locally."""
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            client.confirm_homeserver(server.url)
            for method, path, body in (
                ("GET", "/.well-known/matrix/client?access_token=private", None),
                ("GET", "/_matrix/client/v3/login/", None),
                ("GET", "/_matrix/client/v3/%6cogin", None),
                ("GET", "https://other.invalid/_matrix/client/v3/login", None),
                ("GET", "/_matrix/client/v3/account/whoami", None),
                ("POST", "/_matrix/client/v3/login", '{"type":"m.login.token","token":"private"}'),
            ):
                with self.subTest(path=path), self.assertRaises(MatrixSessionError):
                    await client.send(method, path, body)
            client.user = "@other:fixture.invalid"
            with self.assertRaises(MatrixSessionError):
                await client.login("private-password")
            self.assertEqual(server.requests, [])

    async def test_drains_close_when_repeated_cancellation_interrupts_cleanup(self) -> None:
        """Given held physical close; When cancelled twice; Then the first cancellation waits."""
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            await client.discovery_info()
            session = client.client_session
            assert session is not None
            async with held_http_close() as gate:
                closing = asyncio.create_task(client.close())
                try:
                    await gate.entered.wait()
                    closing.cancel("first")
                    await turn()
                    closing.cancel("second")
                    await turn()
                    self.assertFalse(closing.done())
                    gate.release.set()
                    with self.assertRaises(asyncio.CancelledError) as caught:
                        await closing
                    self.assertEqual(caught.exception.args, ("first",))
                    self.assertTrue(session.closed)
                finally:
                    gate.release.set()
                    await asyncio.gather(closing, return_exceptions=True)
            with self.assertRaises(MatrixSessionError):
                await client.discovery_info()
