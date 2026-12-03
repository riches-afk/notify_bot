import asyncio
import json
import logging
import os
import signal
import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from urllib.parse import quote, urlsplit

from websockets.asyncio.server import ServerConnection, serve

from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    EngineConfig,
    MatrixConfig,
    NetworkConfig,
    ProxyConfig,
    RelayConfig,
    RouteConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload
from tests.manual.cli_process import ChildLimits, PythonChild, python_child, relay_command
from tests.manual.matrix_managed_fixture import MATRIX_CLIENT_ID, managed_matrix_identity
from tests.manual.matrix_server import MatrixServer, matrix_server
from tests.manual.phase7_control_io import CommandResult, scan_private_output
from tests.manual.socks5_proxy import SocksProxy, socks5_proxy
from tests.sources.tls_fixture import tls_certificate

ROOT: Final = Path(__file__).resolve().parents[2]
DOMAIN: Final = "proxy-source.invalid"
AUTH: Final = ("proxy-cli-user:@/?#%[]", "proxy-cli-password:@/?#%[]")
BODY: Final = "proxy-cli-private-body-7a80c4"
PICKLE: Final = "proxy-cli-private-pickle-" * 2
USER_ENV: Final = "GLOBAL_PROXY_USER"
PASSWORD_ENV: Final = "GLOBAL_PROXY_PASSWORD"


class ProxyFeed:
    def __init__(self) -> None:
        self.connections = 0
        self.sent = asyncio.Event()

    async def handle(self, connection: ServerConnection) -> None:
        self.connections += 1
        await connection.send(json.dumps({"id": "proxy-event-1", "body": BODY}))
        self.sent.set()
        await connection.wait_closed()


@dataclass(frozen=True, slots=True)
class ProxyCliFixture:
    root: Path
    config: Path
    database: Path
    snapshot: RoutingSnapshot
    layout: MatrixStorageLayout
    ready: MatrixReady = field(repr=False)
    proxy: SocksProxy
    server: MatrixServer
    feed: ProxyFeed
    source_port: int
    matrix_port: int
    environment: dict[str, str] = field(repr=False)
    canaries: tuple[str, ...] = field(repr=False)

    async def invoke(
        self, arguments: tuple[str, ...], environment: Mapping[str, str] | None = None,
    ) -> CommandResult:
        async with python_child(
            ("-m", "relay_engine", *arguments), cwd=self.root,
            environment=self.environment if environment is None else environment,
            limits=ChildLimits(deadline_seconds=15, shutdown_seconds=5),
        ) as child:
            try:
                code = await child.wait()
            finally:
                await child.aclose()
                scan_private_output(child, self.canaries)
            assert not child.forced_kill and not child.deadline_expired, "command_deadline"
            assert child.signals_sent == 0, "command_required_signal"
            assert max(child.stdout_path.stat().st_size, child.stderr_path.stat().st_size) <= 65536
            return CommandResult(
                code, child.stdout_path.read_bytes(), child.stderr_path.read_bytes(),
            )

    async def matrix(
        self, command: str, *arguments: str, environment: Mapping[str, str] | None = None,
    ) -> CommandResult:
        return await self.invoke((
            "matrix", command, "-c", str(self.config), "--client-id", self.ready.client_id,
            *arguments,
        ), environment)

    @asynccontextmanager
    async def daemon(self) -> AsyncIterator[PythonChild]:
        async with python_child(
            relay_command(self.config), cwd=self.root, environment=self.environment,
            limits=ChildLimits(deadline_seconds=30, shutdown_seconds=5),
        ) as child:
            try:
                yield child
                assert child.returncode is None, "daemon_exited_before_sigterm"
                child.send_signal(signal.SIGTERM)
                async with asyncio.timeout(5):
                    code = await child.wait()
                assert code == 0 and child.signals_sent == 1, "daemon_unclean_exit"
                assert not (child.forced_kill or child.deadline_expired or child.unexpected_exit)
            finally:
                await child.aclose()
                scan_private_output(child, self.canaries)


@asynccontextmanager
async def proxy_cli_fixture() -> AsyncIterator[ProxyCliFixture]:
    """Own a private, supported-only real-CLI setup; all provider traffic remains loopback."""
    logger = logging.Logger("relay.tests.proxy-cli-wss")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    feed = ProxyFeed()
    with TemporaryDirectory(prefix="relay-proxy-cli-") as directory, tls_certificate(
        prefix="relay-proxy-cli-tls-", dns_names=(DOMAIN,),
    ) as tls:
        root = Path(directory)
        async with (
            matrix_server() as server,
            socks5_proxy(credentials=AUTH, aliases=(DOMAIN,)) as proxy,
            serve(feed.handle, "127.0.0.1", 0, ssl=tls.server_context, logger=logger,
                  open_timeout=2, close_timeout=2, max_queue=4, compression=None) as source,
        ):
            source_port = source.sockets[0].getsockname()[1]
            source_url = f"wss://{DOMAIN}:{source_port}/"
            layout = MatrixStorageLayout(root / "matrix")
            ready = managed_matrix_identity(layout, server, PICKLE)
            ca = root / "ca.pem"
            matrix_ca = server.client_ssl_context.get_ca_certs(binary_form=True)[0]
            ca.write_text(tls.certificate_path.read_text(encoding="ascii")
                          + ssl.DER_cert_to_PEM_cert(matrix_ca), encoding="ascii")
            database = root / "inbox.db"
            clients = [ClientConfig(id=MATRIX_CLIENT_ID, plugin="matrix_e2ee", options={
                "timeout_seconds": 3,
            })]
            config = RelayConfig(
                schema_version=1, storage=StorageConfig(sqlite_path=str(database)),
                matrix=MatrixConfig(base_path=str(layout.base_path)),
                engine=EngineConfig(shutdown_grace_seconds=3),
                network=NetworkConfig(proxy=ProxyConfig(
                    enabled=True, url=proxy.url, username_env=USER_ENV, password_env=PASSWORD_ENV,
                )),
                sources=(SourceConfig(id="stream", plugin="ws_json", timeout_seconds=3, options={
                    "url": source_url, "content_path": "body", "content_kind": "text",
                    "external_id_path": "id",
                }),), clients=tuple(clients),
                targets=(TargetConfig(id="room", client_id=MATRIX_CLIENT_ID,
                                      destination={"url_env": "MATRIX_ROOM"}),),
                routes=(RouteConfig(id="forward", source_ids=("stream",), target_ids=("room",)),),
            )
            path = root / "relay.json"
            path.write_text(config.model_dump_json(), encoding="utf-8")
            rules = json.dumps(routing_snapshot_payload(config).model_dump(mode="json"),
                               sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            environment = {
                "PATH": os.defpath, "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "src"))),
                "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1", "SSL_CERT_FILE": str(ca),
                USER_ENV: AUTH[0], PASSWORD_ENV: AUTH[1],
                "NO_PROXY": "*", "no_proxy": "*",
                **{name: "http://127.0.0.1:1" for name in (
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                    "http_proxy", "https_proxy", "all_proxy",
                )},
            }
            private = (
                *AUTH, PICKLE, BODY, ready.access_token, server.url, source_url, proxy.url,
                "Bearer " + ready.access_token, "Traceback",
            )
            canaries = tuple(dict.fromkeys(value for item in private
                                           for value in (item, quote(item, safe=""))))
            matrix_port = urlsplit(server.url).port
            assert matrix_port is not None
            yield ProxyCliFixture(
                root, path, database, RoutingSnapshot(sha256(rules.encode()).hexdigest(), rules),
                layout, ready, proxy, server, feed, source_port, matrix_port, environment, canaries,
            )
