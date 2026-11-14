import asyncio
import logging
import traceback
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_onboarding_transport import (
    MatrixOnboardingAuthClient,
    MatrixOnboardingAuthConfig,
    MatrixOnboardingClient,
)
from tests.infrastructure.test_matrix_onboarding_transport_sas import sas_client
from tests.infrastructure.test_matrix_onboarding_transport_support import onboarding_server


class MatrixOnboardingOriginTests(TestCase):
    def test_allows_canonical_mxid_when_origin_has_explicit_default_port(self) -> None:
        # Given a valid MXID server port, When binding auth identity, Then preserve the exact MXID.
        config = MatrixOnboardingAuthConfig("https://example.org:443", "@sender:example.org:443")

        self.assertEqual(config.user_id, "@sender:example.org:443")

    def test_denies_origin_when_http_credentials_paths_or_aliases_are_present(self) -> None:
        # Given unsafe origin inputs, When constructing auth settings, Then reject without I/O.
        for origin in (
            "http://example.org", "https://user:password@example.org", "https://example.org/api",
            "https://example.org?token=private", "https://example.org#fragment",
            "https://example.org\\elsewhere", "https://example.org:0", "https://example.org:65536",
            "https://example.org/%2e%2e", "https://example.org\n", "https://example_org",
        ):
            with self.subTest(origin=origin), self.assertRaises(MatrixSessionError):
                MatrixOnboardingAuthConfig(origin, "@sender:fixture.invalid")

    def test_denies_budget_when_timeout_is_not_positive_and_finite(self) -> None:
        # Given invalid budgets, When constructing auth settings, Then fail before resources exist.
        for budget in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(MatrixSessionError):
                MatrixOnboardingAuthConfig("https://example.org", "@sender:example.org",
                                           timeout_seconds=budget)


class MatrixOnboardingBoundaryTests(IsolatedAsyncioTestCase):
    async def test_omits_sdk_credentials_when_discovery_runs_after_login(self) -> None:
        # Given a returned token, When SDK performs discovery/login-info again, Then omit all auth.
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            client.confirm_homeserver(server.url)
            await client.login("private-password")

            await client.discovery_info()
            await client.login_info()

            for request in server.requests:
                self.assertNotIn("Authorization", request.headers)
                self.assertNotIn("access_token", request.path)

    async def test_denies_confirmation_when_discovery_returns_nonorigin_or_downgrade(self) -> None:
        # Given malicious discovery metadata, When confirming it, Then never send a password.
        for origin in ("http://example.org", "https://example.org/path",
                       "https://user:password@example.org"):
            async with onboarding_server() as server, MatrixOnboardingAuthClient(
                MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                           ssl_context=server.tls),
            ) as client:
                server.resolved_origin = origin
                response = await client.discovery_info()

                with self.assertRaises(MatrixSessionError):
                    client.confirm_homeserver(response.homeserver_url)

                self.assertEqual(len(server.requests), 1)

    async def test_bounds_request_when_sdk_timeout_is_zero(self) -> None:
        # Given held response, When nio passes a zero timeout, Then use the positive transport cap.
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       timeout_seconds=0.03, ssl_context=server.tls),
        ) as client:
            server.hold = True

            with self.assertRaises(MatrixSessionError):
                async with asyncio.timeout(1):
                    await client.send("GET", "/.well-known/matrix/client", timeout=0)

            self.assertEqual(len(server.requests), 1)

    async def test_saves_account_before_wire_when_onboarding_uploads_keys(self) -> None:
        # Given durable save, When uploading account keys, Then durability precedes the request.
        async with onboarding_server() as server:
            reference = sas_client(server)
            saved: list[int] = []

            async def save() -> None:
                saved.append(len(server.requests))

            policy = type(reference.policy)(reference.policy.room_id, save_account=save)
            async with MatrixOnboardingClient(reference.settings, policy) as client:
                await client.send("POST", "/_matrix/client/v3/keys/upload", "{}")

            self.assertEqual(saved, [0])
            self.assertEqual(len(server.requests), 1)

    async def test_preserves_tls_verification_when_authenticated_client_uses_guard(self) -> None:
        # Given a private server CA, When SAS uses system roots, Then reject before HTTP.
        async with onboarding_server() as server:
            reference = sas_client(server)
            async with MatrixOnboardingClient(
                replace(reference.settings, ssl_context=None), reference.policy,
            ) as client:
                with self.assertRaises(MatrixSessionError):
                    await client.whoami()

            self.assertEqual(server.requests, [])

    async def test_stops_password_when_confirmed_origin_redirects_to_other_origin(self) -> None:
        # Given a login redirect, When sending the password, Then no credential reaches its target.
        async with (
            onboarding_server() as server, onboarding_server() as target,
            MatrixOnboardingAuthClient(MatrixOnboardingAuthConfig(
                server.url, "@sender:fixture.invalid", ssl_context=server.tls,
            )) as client,
        ):
            client.confirm_homeserver(server.url)
            server.status = 307
            server.redirect_to = target.url + "/exfiltrate"

            with self.assertRaises(MatrixSessionError):
                await client.login("private-login-password")

            self.assertEqual(len(server.requests), 1)
            self.assertIn("private-login-password", server.requests[0].body)
            self.assertEqual(target.requests, [])

    async def test_redacts_sdk_error_when_server_returns_error_with_http_success(self) -> None:
        # Given a secret-bearing SDK error, When login parses it, Then expose only a safe category.
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            client.confirm_homeserver(server.url)
            server.payload = {"errcode": "M_FORBIDDEN", "error": "private-provider-error"}

            with self.assertLogs(level="DEBUG") as captured:
                with self.assertRaises(MatrixSessionError) as caught:
                    await client.login("private-login-password")
                logging.getLogger("nio.responses").warning("unrelated-sdk-visible")

            rendered = "\n".join(captured.output)
            rendered += "".join(traceback.format_exception(caught.exception))
            self.assertIn("unrelated-sdk-visible", rendered)
            for secret in ("private-login-password", "private-provider-error", server.url):
                self.assertNotIn(secret, rendered)

    async def test_denies_relogin_when_successful_session_already_exists(self) -> None:
        # Given a retained login, When another password login is requested, Then no new device.
        async with onboarding_server() as server, MatrixOnboardingAuthClient(
            MatrixOnboardingAuthConfig(server.url, "@sender:fixture.invalid",
                                       ssl_context=server.tls),
        ) as client:
            client.confirm_homeserver(server.url)
            await client.login("private-password")

            with self.assertRaises(MatrixSessionError):
                await client.login("private-password")

            self.assertEqual(len(server.requests), 1)
