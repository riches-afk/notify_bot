import ssl
from typing import assert_never
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.infrastructure.config_schema import ProxyConfig
from relay_engine.infrastructure.secrets import SecretResolver
from tests.application.matrix_onboarding_login_fixture import (
    LoginPrompts,
    MatrixOnboardingLoginFixture,
)
from tests.manual.matrix_onboarding_server import matrix_onboarding_server
from tests.manual.matrix_onboarding_wire import OnboardingKind
from tests.manual.socks5_proxy import socks5_proxy


class MatrixOnboardingLoginNetworkTests(MatrixOnboardingLoginFixture):
    async def test_logs_in_at_confirmed_origin_when_discovery_delegates(self) -> None:
        """Given delegated discovery; When confirming its HTTPS origin; Then login only there."""
        async with matrix_onboarding_server() as destination:
            self.server.discovery_origin = destination.url
            account = destination.account("sender", mxid_server=self.server)
            self.prompts = LoginPrompts(account, destination.url, destination.room_id)
            certificate = destination.client_ssl_context.get_ca_certs(binary_form=True)[0]
            self.ca.write_text(self.ca.read_text() + ssl.DER_cert_to_PEM_cert(certificate))
            with patch.object(SecretResolver, "get", side_effect=AssertionError("secret read")):
                result = await self.login()
            self.assertEqual(result.homeserver, destination.url)
            self.assertEqual(result.user_id, account.user_id)
            self.assertEqual(self.server.login_count, 0)
            self.assertEqual(destination.login_count, 1)
            self.assertEqual([item.kind for item in self.server.onboarding_records], ["discovery"])
            self.assertEqual([item.kind for item in destination.onboarding_records],
                             ["login_info", "login"])
            self.assertEqual((destination.timeline, destination.to_device), ([], []))
        self.assert_no_sends()

    async def test_refuses_password_when_discovered_origin_tls_is_untrusted(self) -> None:
        """Given untrusted delegated TLS; When checking login flows; Then never ask a password."""
        async with matrix_onboarding_server() as destination:
            self.server.discovery_origin = destination.url
            self.prompts.origin = destination.url
            with self.assertRaises(MatrixSessionError):
                await self.login()
            self.assertEqual(self.prompts.calls, ["user_id", "confirm"])
            self.assertEqual(destination.request_count, 0)
            self.assertFalse(self.credentials.exists())

    async def test_refuses_password_when_server_has_no_password_flow(self) -> None:
        """Given no password flow; When onboarding; Then no password prompt or login occurs."""
        original = self.server._ack

        async def without_password(
            request: web.Request, response: web.Response, kind: OnboardingKind,
        ) -> web.Response:
            match kind:
                case "login_info":
                    return web.json_response({"flows": [{"type": "m.login.sso"}]})
                case "discovery" | "login" | "verification":
                    return await original(request, response, kind)
                case unreachable:
                    assert_never(unreachable)

        with (patch.object(self.server, "_ack", without_password),
              self.assertRaises(MatrixOnboardingError)):
            await self.login()
        self.assertEqual(self.prompts.calls, ["user_id", "confirm"])
        self.assertEqual(self.server.login_attempt_count, 0)
        self.assertFalse(self.credentials.exists())

    async def test_uses_proxy_for_all_http_when_explicit_proxy_is_configured(self) -> None:
        """Given explicit SOCKS credentials; When onboarding; Then proxy all HTTP."""
        values = {"ONBOARD_PROXY_USER": "fixture-user", "ONBOARD_PROXY_PASSWORD": "fixture-secret"}
        lookups: list[str] = []

        def secret(resolver: SecretResolver, name: str) -> str:
            lookups.append(name)
            return values[name]

        async with socks5_proxy(credentials=("fixture-user", "fixture-secret")) as proxy:
            self.bind_proxy(ProxyConfig(
                enabled=True, url=proxy.url, username_env="ONBOARD_PROXY_USER",
                password_env="ONBOARD_PROXY_PASSWORD",
            ))
            with patch.object(SecretResolver, "get", autospec=True, side_effect=secret):
                result = await self.login()
            self.assertEqual(result.user_id, self.account.user_id)
            self.assertEqual(lookups, ["ONBOARD_PROXY_USER", "ONBOARD_PROXY_PASSWORD"])
            self.assertGreaterEqual(proxy.connection_count, 3)
            self.assertTrue(all(item.host == "127.0.0.1" for item in proxy.requests))
        self.assert_no_sends()

    async def test_refuses_direct_fallback_when_explicit_proxy_rejects_connect(self) -> None:
        """Given rejecting SOCKS; When discovering; Then never contact the homeserver directly."""
        async with socks5_proxy(reject=True) as proxy:
            self.bind_proxy(ProxyConfig(enabled=True, url=proxy.url))
            with self.assertRaises(MatrixSessionError):
                await self.login()
            self.assertEqual(proxy.connection_count, 1)
            self.assertEqual(self.server.request_count, 0)
            self.assertEqual(self.prompts.calls, ["user_id"])
            self.assertFalse(self.credentials.exists())

    async def test_refuses_prompt_when_explicit_proxy_secret_is_unavailable(self) -> None:
        """Given missing proxy credentials; When onboarding; Then fail before prompting or HTTP."""
        self.bind_proxy(ProxyConfig(
            enabled=True, url="socks5://127.0.0.1:9", username_env="ONBOARD_PROXY_USER",
            password_env="ONBOARD_PROXY_PASSWORD",
        ))
        with (patch.dict("os.environ", {}, clear=True), self.assertRaises(ConfigurationError)):
            await self.login()
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual(self.server.request_count, 0)

    async def test_refuses_prompt_when_global_proxy_bindings_are_unsupported(self) -> None:
        """Given an incompatible global proxy source; When onboarding; Then fail without secrets."""
        self.bind_proxy(ProxyConfig(enabled=True, url="socks5://127.0.0.1:9"), supported=False)
        with (patch.object(SecretResolver, "get", side_effect=AssertionError("secret read")),
              self.assertRaises(ConfigurationError)):
            await self.login()
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual(self.server.request_count, 0)
