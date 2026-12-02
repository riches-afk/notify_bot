import asyncio
import ssl
import traceback
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixOperationSelection
from relay_engine.infrastructure import matrix_api as nio
from relay_engine.infrastructure.config_schema import ProxyConfig
from relay_engine.infrastructure.matrix_operation_config import read_matrix_operation_config
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient
from relay_engine.infrastructure.secrets import SecretResolver
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_proxy_fixture import (
    PROXY_AUTH,
    PROXY_TARGET,
    direct_connection,
    proxy_client,
    proxy_matrix_server,
    resolved_proxy,
)
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.manual.matrix_state import MatrixFault
from tests.manual.socks5_proxy import SocksConnect, socks5_proxy


class MatrixProxyTests(IsolatedAsyncioTestCase):
    async def test_redacts_when_connector_raises_expected_non_aiohttp_failures(self) -> None:
        """Given secret-bearing connector errors; When requesting; Then expose safe failures."""
        for error_type in (ProxyConnectionError, ProxyTimeoutError, ProxyError, OSError):
            async with proxy_matrix_server() as server, socks5_proxy() as proxy, proxy_client(
                server, resolved_proxy(proxy, PROXY_AUTH),
            ) as client:
                with (
                    patch.object(ProxyConnector, "connect", side_effect=error_type(PROXY_AUTH[1])),
                    self.assertRaises(MatrixSessionError) as caught,
                ):
                    await client.whoami()
                self.assertEqual(caught.exception.category, "transient")
                rendered = "".join(traceback.format_exception(caught.exception))
                self.assertNotIn(PROXY_AUTH[1], rendered)
                self.assertEqual(server.request_count, 0)

    async def test_uses_remote_dns_when_proxy_is_authenticated_or_anonymous(self) -> None:
        """Given an alias unknown to local DNS; When whoami runs; Then SOCKS uses ATYP 3 and TLS."""
        for credentials in (None, PROXY_AUTH):
            with self.subTest(authenticated=credentials is not None):
                async with proxy_matrix_server() as server, socks5_proxy(
                    credentials=credentials, aliases=(PROXY_TARGET,),
                ) as proxy, proxy_client(server, resolved_proxy(proxy, credentials)) as client:
                    response = await client.whoami()
                    self.assertIsInstance(response, nio.WhoamiResponse)
                    self.assertEqual(server.request_count, 1)
                    self.assertEqual(proxy.requests, (
                        SocksConnect(PROXY_TARGET, int(server.url.rsplit(":", 1)[1]), 3),
                    ))
                    self.assertEqual(proxy.auth_failures, 0)
                self.assertTrue(proxy.closed)
                self.assertEqual(proxy.active_connections, 0)

    async def test_fails_closed_when_proxy_rejects_or_authentication_fails(self) -> None:
        """Given reachable origin; When proxy negotiation fails; Then no direct HTTP or secrets."""
        for reject in (False, True):
            with self.subTest(reject=reject):
                async with proxy_matrix_server() as server, socks5_proxy(
                    credentials=PROXY_AUTH, reject=reject,
                ) as proxy, proxy_client(server, resolved_proxy(
                    proxy, PROXY_AUTH if reject else (PROXY_AUTH[0], "wrong-private-password"),
                )) as reference, GuardedMatrixClient(
                    direct_connection(reference, server), reference.policy,
                ) as client:
                    with self.assertRaises(MatrixSessionError) as caught:
                        await client.whoami()
                    self.assertEqual(caught.exception.category, "transient")
                    self.assertEqual(server.request_count, 0)
                    self.assertEqual(proxy.connection_count, 1)
                    self.assertEqual(proxy.auth_failures, 0 if reject else 1)
                    rendered = "".join(traceback.format_exception(caught.exception))
                    rendered += repr(client.settings) + repr(client.settings.proxy)
                    for secret in (*PROXY_AUTH, "wrong-private-password", proxy.url, server.url):
                        self.assertNotIn(secret, rendered)

    async def test_fails_closed_when_proxy_listener_is_unreachable(self) -> None:
        """Given a closed proxy port and reachable origin; When connecting; Then never fall back."""
        async with socks5_proxy() as proxy:
            endpoint = resolved_proxy(proxy)
        async with proxy_matrix_server() as server, proxy_client(server, endpoint) as reference, \
                GuardedMatrixClient(direct_connection(reference, server),
                                    reference.policy) as client:
            with self.assertRaises(MatrixSessionError) as caught:
                await client.whoami()
            self.assertEqual(caught.exception.category, "transient")
            self.assertEqual(server.request_count, 0)

    async def test_rejects_tls_when_proxy_reaches_untrusted_or_mismatched_origin(self) -> None:
        """Given proxy CONNECT success; When CA or hostname verification fails; Then zero HTTP."""
        for trusted in (False, True):
            with self.subTest(trusted=trusted):
                async with proxy_matrix_server() as server, socks5_proxy(
                    aliases=(PROXY_TARGET, "wrong-target.invalid"),
                ) as proxy, proxy_client(server, resolved_proxy(proxy)) as reference:
                    settings = replace(reference.settings, ssl_context=(
                        server.client_ssl_context if trusted else ssl.create_default_context()
                    ))
                    if trusted:
                        settings = replace(settings, connection=replace(settings.connection,
                            homeserver=server.url.replace("127.0.0.1", "wrong-target.invalid")))
                    async with GuardedMatrixClient(settings, reference.policy) as client:
                        with self.assertRaises(MatrixSessionError):
                            await client.whoami()
                        self.assertEqual(server.request_count, 0)
                        self.assertEqual(len(proxy.requests), 1)

    async def test_attempts_once_when_proxy_origin_disconnects_or_rate_limits(self) -> None:
        """Given a real tunneled HTTP fault; When GET fails; Then the wire sees one attempt."""
        for fault in (MatrixFault(disconnect=True), MatrixFault(status=429)):
            async with proxy_matrix_server() as server, socks5_proxy(
                aliases=(PROXY_TARGET,),
            ) as proxy, proxy_client(server, resolved_proxy(proxy)) as client:
                server.faults["whoami"] = fault
                with self.assertRaises(MatrixSessionError):
                    await client.whoami()
                self.assertEqual(server.request_count, 1)
                self.assertEqual(proxy.connection_count, 1)

    async def test_bounds_request_when_proxy_origin_holds_response(self) -> None:
        """Given held tunneled sync; When HTTP budget expires; Then fail once without retry."""
        async with proxy_matrix_server() as server, socks5_proxy(
            aliases=(PROXY_TARGET,),
        ) as proxy, proxy_client(server, resolved_proxy(proxy)) as reference, GuardedMatrixClient(
            replace(reference.settings, timeout_seconds=0.05), reference.policy,
        ) as client:
            server.faults["sync"] = MatrixFault(hold=True)
            with self.assertRaises(MatrixSessionError):
                await client.sync(timeout=0, full_state=True)
            self.assertEqual(server.request_count, 1)

    async def test_drains_close_when_proxy_transport_is_repeatedly_cancelled(self) -> None:
        """Given an established SOCKS session; When close is cancelled twice; Then drain first."""
        async with proxy_matrix_server() as server, socks5_proxy(
            aliases=(PROXY_TARGET,),
        ) as proxy, proxy_client(server, resolved_proxy(proxy)) as client:
            await client.whoami()
            session = client.client_session
            assert session is not None
            async with held_http_close() as gate:
                task = asyncio.create_task(client.close())
                await gate.entered.wait()
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(session.closed)
            async with asyncio.timeout(2):
                await asyncio.gather(*proxy._tasks)
            with self.assertRaises(MatrixSessionError):
                await client.whoami()


class MatrixOperationProxyConfigTests(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="matrix-operation-proxy-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "relay.yaml"
        self.text = f"schema_version: 1\nmatrix: {{base_path: {self.path.parent / 'matrix'}}}\n"
        self.text += """
network:
  proxy:
    enabled: true
    url: socks5://projection-proxy.invalid:1080
    username_env: MISSING_PROXY_USERNAME
    password_env: MISSING_PROXY_PASSWORD
clients:
  - {id: '18446744073709551615', plugin: matrix_e2ee, options: {}}
  - {id: other, plugin: apprise, enabled: false}
sources:
  - {id: source, plugin: custom_source, enabled: false}
targets:
  - {id: room, client_id: '18446744073709551615', destination: {url_env: MISSING_MATRIX_ROOM}}
"""
        self.selection = MatrixOperationSelection(self.path, "18446744073709551615", "room")

    def test_projects_proxy_when_offline_inspector_skips_network_validation(self) -> None:
        """Given offline incompatible bindings; When reading; Then project unresolved proxy."""
        self.path.write_text(self.text.replace("enabled: false", "enabled: true"), encoding="utf-8")
        with patch.object(SecretResolver, "get", side_effect=AssertionError("must remain offline")):
            config = read_matrix_operation_config(self.selection)
        self.assertEqual(config.proxy, ProxyConfig(
            enabled=True, url="socks5://projection-proxy.invalid:1080",
            username_env="MISSING_PROXY_USERNAME",
            password_env="MISSING_PROXY_PASSWORD",
        ))
        self.assertEqual(config.destination, {"url_env": "MISSING_MATRIX_ROOM"})
        self.assertNotIn("projection-proxy", repr(config))

    def test_rejects_network_when_full_configuration_has_unsupported_enabled_binding(self) -> None:
        """Given an unrelated enabled binding; When network validation runs; Then fail closed."""
        for plugin in ("apprise", "custom_source"):
            self.path.write_text(self.text.replace(f"plugin: {plugin}, enabled: false",
                                                  f"plugin: {plugin}, enabled: true"),
                                 encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                read_matrix_operation_config(self.selection, validate_network=True)

    def test_projects_proxy_when_network_bindings_are_valid_without_resolving_secrets(self) -> None:
        """Given supported enabled bindings; When validating; Then project without secret reads."""
        self.path.write_text(self.text, encoding="utf-8")
        with patch.object(SecretResolver, "get", side_effect=AssertionError("unresolved secrets")):
            config = read_matrix_operation_config(self.selection, validate_network=True)
        self.assertIsNotNone(config.proxy)
        assert config.proxy is not None
        self.assertEqual(config.proxy.url, "socks5://projection-proxy.invalid:1080")
