import asyncio
import traceback
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_onboarding_transport import (
    MatrixOnboardingAuthClient,
    MatrixOnboardingAuthConfig,
    MatrixOnboardingClient,
)
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_proxy_fixture import PROXY_AUTH, resolved_proxy
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.infrastructure.test_matrix_onboarding_transport_sas import SCOPE, key_message, sas_client
from tests.infrastructure.test_matrix_onboarding_transport_support import onboarding_server
from tests.manual.socks5_proxy import SocksConnect, socks5_proxy

TARGET = "onboard-target.invalid"


class MatrixOnboardingProxyTests(IsolatedAsyncioTestCase):
    async def test_uses_proxy_dns_when_authentication_and_sas_have_explicit_proxy(self) -> None:
        # Given a target absent from local DNS, When using SOCKS, Then send hostname with ATYP 3.
        for credentials in (None, PROXY_AUTH):
            async with onboarding_server() as server, socks5_proxy(
                credentials=credentials, aliases=(TARGET,),
            ) as proxy:
                origin = server.url.replace("127.0.0.1", TARGET)
                settings = MatrixOnboardingAuthConfig(origin, "@sender:fixture.invalid",
                    ssl_context=server.tls, proxy=resolved_proxy(proxy, credentials))
                async with MatrixOnboardingAuthClient(settings) as client:
                    await client.discovery_info()
                    client.confirm_homeserver(origin)
                    await client.login_info()
                    await client.login("private-login-password")
                reference = sas_client(server)
                settings_sas = replace(reference.settings,
                    connection=replace(reference.settings.connection, homeserver=origin),
                    proxy=resolved_proxy(proxy, credentials))
                async with MatrixOnboardingClient(settings_sas, reference.policy) as authenticated:
                    with authenticated.policy.sas(SCOPE):
                        await authenticated.to_device(key_message(), tx_id=SCOPE.request_id)
                self.assertEqual(proxy.requests, (
                    SocksConnect(TARGET, int(server.url.rsplit(":", 1)[1]), 3),
                    SocksConnect(TARGET, int(server.url.rsplit(":", 1)[1]), 3),
                ))
                self.assertEqual(len(server.requests), 4)
                self.assertEqual(proxy.auth_failures, 0)
                self.assertNotIn("Authorization", server.requests[2].headers)
            self.assertTrue(proxy.closed)
            self.assertEqual(proxy.active_connections, 0)

    async def test_denies_fallback_when_explicit_proxy_is_rejected_or_unreachable(self) -> None:
        # Given a reachable origin, When the explicit proxy fails, Then never connect directly.
        for unreachable in (False, True):
            async with onboarding_server() as server:
                async with socks5_proxy(reject=True) as proxy:
                    endpoint = resolved_proxy(proxy)
                    config = MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                        ssl_context=server.tls, proxy=endpoint)
                    if not unreachable:
                        async with MatrixOnboardingAuthClient(config) as client:
                            with self.assertRaises(MatrixSessionError):
                                await client.discovery_info()
                        self.assertEqual(proxy.connection_count, 1)
                if unreachable:
                    async with MatrixOnboardingAuthClient(config) as client:
                        with self.assertRaises(MatrixSessionError):
                            await client.discovery_info()
                self.assertEqual(server.requests, [])

    async def test_redacts_errors_when_proxy_connector_reports_expected_failure(self) -> None:
        # Given connector errors containing secrets, When discovery fails, Then return safe errors.
        for error in (ProxyConnectionError, ProxyTimeoutError, ProxyError, OSError):
            async with onboarding_server() as server, socks5_proxy() as proxy:
                config = MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                    ssl_context=server.tls, proxy=resolved_proxy(proxy, PROXY_AUTH))
                async with MatrixOnboardingAuthClient(config) as client:
                    with (patch.object(ProxyConnector, "connect", side_effect=error(PROXY_AUTH[1])),
                          self.assertRaises(MatrixSessionError) as caught):
                        await client.discovery_info()
                    rendered = "".join(traceback.format_exception(caught.exception))
                    self.assertNotIn(PROXY_AUTH[1], rendered)
                    self.assertNotIn(server.url, rendered)
                    self.assertEqual(server.requests, [])

    async def test_drains_close_when_authenticated_proxy_client_is_cancelled_twice(self) -> None:
        # Given an active tunnel, When close is repeatedly cancelled, Then physically close first.
        async with onboarding_server() as server, socks5_proxy(aliases=(TARGET,)) as proxy:
            config = MatrixOnboardingAuthConfig(server.url.replace("127.0.0.1", TARGET),
                "@sender:fixture.invalid", ssl_context=server.tls, proxy=resolved_proxy(proxy))
            async with MatrixOnboardingAuthClient(config) as client:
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
                        with self.assertRaises(asyncio.CancelledError):
                            await closing
                        self.assertTrue(session.closed)
                    finally:
                        gate.release.set()
                        await asyncio.gather(closing, return_exceptions=True)
            async with asyncio.timeout(2):
                await asyncio.gather(*proxy._tasks)
