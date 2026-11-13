from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.matrix_runtime import create_matrix_session
from relay_engine.application.source_runtime import OwnedPollingSource, open_source_runtime
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.matrix_registry_wiring_fixture import (
    MatrixRegistryWiringFixture,
    matrix_preflight_guard,
)
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runtime_fixture import (
    RecordingSecrets,
    http_config,
    source_configuration,
)
from tests.application.test_network_runtime import proxy_configuration
from tests.application.ws_supervisor_fixture import StreamReports
from tests.clients.matrix_fixture import RecordingMatrixSession


@asynccontextmanager
async def polling_sources(parsed: ParsedConfiguration, streaming: bool, secrets: RecordingSecrets
                          ) -> AsyncIterator[tuple[OwnedPollingSource, ...]]:
    if streaming:
        async with open_streaming_source_runtime(
            parsed, secrets=secrets, reporter=StreamReports(),
        ) as owned:
            yield owned.polling
    else:
        async with open_source_runtime(parsed, secrets=secrets) as owned_polling:
            yield owned_polling


class NetworkFactoryBindingTests(IsolatedAsyncioTestCase):
    async def test_projects_http_proxy_when_either_source_runtime_opens(self) -> None:
        """Given proxy credentials; When each HTTP owner opens; Then bind once without SDK I/O."""
        parsed = proxy_configuration(source_configuration([
            http_config("first"), http_config("second"),
        ]), authenticated=True)
        for streaming in (False, True):
            secrets = RecordingSecrets({
                "POLL_AUTH": "private-http", "PROXY_USER": "private-user",
                "PROXY_PASSWORD": "private-password",
            })
            with self.subTest(streaming=streaming), patch(
                "httpx.AsyncClient", side_effect=AssertionError("eager HTTP allocation"),
            ):
                async with polling_sources(parsed, streaming, secrets) as owned:
                    source = owned[0].source
                    assert isinstance(source, HttpJsonPollSource)
                    self.assertEqual(source._settings.proxy, Socks5Proxy(
                        "proxy.invalid", 1080, ("private-user", "private-password"),
                    ))
                    self.assertIs(owned[0].binding.config_hash, parsed.snapshot.config_hash)
                    sibling = owned[1].source
                    assert isinstance(sibling, HttpJsonPollSource)
                    self.assertIs(sibling._settings.proxy, source._settings.proxy)
                self.assertEqual(secrets.lookups, [
                    "PROXY_USER", "PROXY_PASSWORD", "POLL_AUTH", "POLL_AUTH",
                ])

    async def test_projects_polymarket_proxy_when_either_source_runtime_opens(self) -> None:
        """Given proxy policy; When each Polymarket owner opens; Then bind the native settings."""
        parsed = proxy_configuration(source_configuration([polymarket_config()]))
        for streaming in (False, True):
            with self.subTest(streaming=streaming), patch(
                "httpx.AsyncClient", side_effect=AssertionError("eager Polymarket allocation"),
            ):
                async with polling_sources(parsed, streaming, RecordingSecrets()) as owned:
                    source = owned[0].source
                    assert isinstance(source, PolymarketTop10Source)
                    self.assertEqual(source._settings.proxy, Socks5Proxy("proxy.invalid", 1080))

    async def test_projects_websocket_proxy_when_streaming_runtime_opens(self) -> None:
        """Given WSS with proxy policy; When opening; Then bind without connecting."""
        parsed = proxy_configuration(source_configuration([{
            "id": "live", "plugin": "ws_json", "options": {
                "url": "wss://unused.invalid", "content_path": "body", "content_kind": "text",
                "external_id_path": "id",
            },
        }]))
        with patch("relay_engine.sources.ws_connection.connect",
                   side_effect=AssertionError("eager WSS connection")):
            async with open_streaming_source_runtime(
                parsed, secrets=RecordingSecrets(), reporter=StreamReports(),
            ) as owned:
                source = owned.streaming[0].source
                assert isinstance(source, WsJsonSource)
                self.assertEqual(source._settings.proxy, Socks5Proxy("proxy.invalid", 1080))


class MatrixProxyFactoryBindingTests(MatrixRegistryWiringFixture):
    async def test_binds_proxy_when_default_matrix_client_first_sends(self) -> None:
        """Given a proxied default registry; When sending; Then its lazy two-argument port binds."""
        config = proxy_configuration(self.parsed, authenticated=True).config
        self.secrets.values.update(PROXY_USER="private-user", PROXY_PASSWORD="private-password")
        received: list[Socks5Proxy | None] = []
        session = RecordingMatrixSession()

        def create(options: MatrixOptions, connection: MatrixConnection, *,
                   proxy: Socks5Proxy | None = None) -> MatrixSession:
            received.append(proxy)
            return session

        with (matrix_preflight_guard(), patch(
            "relay_engine.application.client_registry.create_matrix_session", new=create,
        )):
            async with open_client_runtime(config, secrets=self.secrets) as runtime:
                client = await runtime.bindings.validate_candidate(self.candidate, self.snapshot)
                self.assertEqual(received, [])
                await client.send(self.candidate.request)
        self.assertEqual(received, [Socks5Proxy(
            "proxy.invalid", 1080, ("private-user", "private-password"),
        )])
        self.assertFalse(self.store.exists())
        self.assertFalse(self.database.exists())

    def test_forwards_proxy_when_lazy_nio_session_is_constructed(self) -> None:
        """Given resolved proxy; When the private factory runs; Then Nio gets explicit policy."""
        options = MatrixOptions()
        connection = MatrixConnection(
            self.secrets.values["MATRIX_HOMESERVER"], self.secrets.values["MATRIX_USER_ID"],
            self.secrets.values["MATRIX_DEVICE_ID"], self.secrets.values["MATRIX_ACCESS_TOKEN"],
            self.secrets.values["MATRIX_PICKLE_KEY"],
        )
        proxy = Socks5Proxy("proxy.invalid", 1080)
        with patch("relay_engine.infrastructure.matrix_session.NioMatrixSession") as constructor:
            create_matrix_session(options, connection, proxy=proxy)
        constructor.assert_called_once_with(options, connection, proxy=proxy)
