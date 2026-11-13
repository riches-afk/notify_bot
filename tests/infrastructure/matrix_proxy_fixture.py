from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from typing import Final
from unittest.mock import patch
from urllib.parse import urlsplit

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.manual.matrix_server import MatrixServer, matrix_server
from tests.manual.socks5_proxy import SocksProxy
from tests.sources.tls_fixture import tls_certificate

PROXY_TARGET: Final = "proxy-target.invalid"
PROXY_AUTH: Final = ("proxy-user:@/?#%[]", "proxy-password:@/?#%[]")


@asynccontextmanager
async def proxy_matrix_server() -> AsyncIterator[MatrixServer]:
    certificate = partial(tls_certificate, dns_names=(PROXY_TARGET,))
    with patch("tests.manual.matrix_server.tls_certificate", certificate):
        async with matrix_server() as server:
            yield server


def resolved_proxy(proxy: SocksProxy, auth: tuple[str, str] | None = None) -> Socks5Proxy:
    endpoint = urlsplit(proxy.url)
    assert endpoint.hostname is not None and endpoint.port is not None
    return Socks5Proxy(endpoint.hostname, endpoint.port, auth)


def proxy_connection(server: MatrixServer) -> MatrixConnection:
    identity = server.provision("sender", "SENDER")
    return MatrixConnection(
        server.url.replace("127.0.0.1", PROXY_TARGET), identity.user_id, identity.device_id,
        identity.access_token, "proxy-private-pickle-key-" * 2,
    )


def proxy_client(server: MatrixServer, proxy: Socks5Proxy) -> GuardedMatrixClient:
    return GuardedMatrixClient(
        MatrixTransportConfig(proxy_connection(server), 2, server.client_ssl_context, proxy=proxy),
        MatrixTransportPolicy(server.room_id),
    )


def direct_connection(client: GuardedMatrixClient, server: MatrixServer) -> MatrixTransportConfig:
    return replace(client.settings, connection=replace(client.settings.connection,
                                                      homeserver=server.url))
