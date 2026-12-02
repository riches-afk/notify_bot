from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    NetworkConfig,
    ProxyConfig,
    RelayConfig,
)
from tests.manual.proxy_cli_fixture import AUTH, PASSWORD_ENV, USER_ENV, proxy_cli_fixture
from tests.manual.proxy_cli_scenario import run_proxy_cli_scenario
from tests.manual.socks5_proxy import socks5_proxy


class GlobalProxyCliTests(IsolatedAsyncioTestCase):
    async def test_provisions_sender_when_global_authenticated_proxy_is_configured(self) -> None:
        """Given global proxy auth; When real CLI provisions; Then Matrix uses SOCKS exclusively."""
        async with proxy_cli_fixture() as fixture:
            result = await fixture.matrix("provision", "--target-id", "room", "--resume")
            self.assertEqual(result.returncode, 0, "provision CLI failed")
            self.assertGreater(fixture.proxy.connection_count, 0, "provision bypassed proxy")
            self.assertEqual(fixture.proxy.auth_failures, 0)
            self.assertEqual({record.port for record in fixture.proxy.requests},
                             {fixture.matrix_port})
            self.assertFalse(fixture.database.exists())

    async def test_decrypts_e2ee_when_runtime_uses_one_global_authenticated_proxy(self) -> None:
        """Given WSS and Matrix; When real Runtime forwards; Then decrypt via global SOCKS."""
        report = await run_proxy_cli_scenario()
        self.assertEqual(
            (report.source_connects, report.decrypted, report.succeeded, report.attempts),
            (1, 1, 1, 1),
        )
        self.assertGreater(report.matrix_connects, 0)
        self.assertTrue(all(count > 0 for count in report.phase_connections))
        self.assertEqual((report.signals_sent, report.offline_commands), (1, 3))

    async def test_denies_direct_fallback_when_configured_proxy_rejects_devices(self) -> None:
        """Given reachable Matrix; When proxy denies devices; Then fail without origin requests."""
        async with proxy_cli_fixture() as fixture:
            provisioned = await fixture.matrix("provision", "--target-id", "room", "--resume")
            self.assertEqual(provisioned.returncode, 0, "provision CLI failed")
            async with socks5_proxy(credentials=AUTH, reject=True) as denied:
                config = RelayConfig.model_validate_json(fixture.config.read_bytes())
                config = config.model_copy(update={"network": NetworkConfig(proxy=ProxyConfig(
                    enabled=True, url=denied.url, username_env=USER_ENV, password_env=PASSWORD_ENV,
                ))})
                fixture.config.write_text(config.model_dump_json(), encoding="utf-8")
                selected = replace(fixture, proxy=denied,
                                   canaries=(*fixture.canaries, denied.url))
                before = fixture.server.request_count, fixture.feed.connections
                result = await selected.matrix("devices", "--target-id", "room")
                self.assertEqual(result.returncode, 1, "devices bypassed rejecting proxy")
                self.assertGreater(denied.connection_count, 0)
                self.assertEqual({record.port for record in denied.requests}, {fixture.matrix_port})
                self.assertEqual((fixture.server.request_count, fixture.feed.connections), before)
                self.assertEqual(denied.auth_failures, 0)
                self.assertFalse(fixture.database.exists())

    async def test_fails_cold_when_global_proxy_coexists_with_enabled_apprise(self) -> None:
        """Given Matrix and Apprise; When real run starts; Then fail before ownership."""
        async with proxy_cli_fixture() as fixture:
            provisioned = await fixture.matrix("provision", "--target-id", "room", "--resume")
            self.assertEqual(provisioned.returncode, 0, "provision CLI failed")
            config = RelayConfig.model_validate_json(fixture.config.read_bytes())
            config = config.model_copy(update={"clients": (*config.clients, ClientConfig(
                id="unsupported", plugin="apprise",
            ))})
            fixture.config.write_text(config.model_dump_json(), encoding="utf-8")
            before = fixture.proxy.connection_count, fixture.server.request_count
            result = await fixture.invoke(("run", "-c", str(fixture.config)))
            self.assertEqual(result.returncode, 1, "enabled Apprise incorrectly started")
            self.assertEqual((fixture.proxy.connection_count, fixture.server.request_count), before)
            self.assertEqual(fixture.feed.connections, 0)
            self.assertFalse(fixture.database.exists())
            self.assertFalse(tuple(fixture.root.glob("*owner*")))
            self.assertFalse(tuple(fixture.root.glob("inbox.db*")))
