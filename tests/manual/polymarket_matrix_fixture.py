import json
import os
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    EngineConfig,
    RelayConfig,
    RetryConfig,
    RouteConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload
from tests.manual.entry_point_fixture import SourceEntryPoint
from tests.manual.matrix_server import MatrixServer
from tests.manual.polymarket_matrix_data import BODY_CANARY, DETAIL_CANARY, PICKLE_KEY
from tests.manual.polymarket_matrix_gamma import GammaFeed


@dataclass(frozen=True, slots=True)
class PipelineFixture:
    root: Path
    config: Path
    database: Path
    snapshot: RoutingSnapshot
    environment: dict[str, str] = field(repr=False)
    canaries: tuple[str, ...] = field(repr=False)


@contextmanager
def polymarket_entry_point() -> Iterator[SourceEntryPoint]:
    with TemporaryDirectory(prefix="polymarket-entry-") as directory:
        path = Path(directory)
        metadata = path / "relay_polymarket_acceptance-0.0.0.dist-info"
        metadata.mkdir(mode=0o700)
        (metadata / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: relay-polymarket-acceptance\nVersion: 0.0.0\n",
            encoding="ascii",
        )
        (metadata / "entry_points.txt").write_text(
            "[relay_engine.sources]\n"
            "loopback_polymarket = tests.manual.polymarket_matrix_plugin:factory\n",
            encoding="ascii",
        )
        yield SourceEntryPoint(path)


@contextmanager
def pipeline_fixture(
    relay_path: Path, gamma: GammaFeed, server: MatrixServer,
) -> Iterator[PipelineFixture]:
    with (
        TemporaryDirectory(prefix="polymarket-matrix-") as directory,
        polymarket_entry_point() as ep,
    ):
        root = Path(directory)
        identity = server.provision("sender", "SENDER")
        certificate = server.client_ssl_context.get_ca_certs(binary_form=True)[0]
        ca = root / "matrix-ca.pem"
        ca.write_text(ssl.DER_cert_to_PEM_cert(certificate), encoding="ascii")
        selected = ep.environment(relay_path, https_ca=gamma.certificate, wss_ca=ca)
        environment = {
            "PATH": os.defpath, "PYTHONPATH": selected["PYTHONPATH"],
            "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1",
            "SSL_CERT_FILE": selected["SSL_CERT_FILE"],
            "LOOPBACK_HTTP_CA": selected["LOOPBACK_HTTP_CA"],
            "PHASE7_RELAY_PATH": str(relay_path.resolve()),
            "MATRIX_HOMESERVER": server.url, "MATRIX_USER_ID": identity.user_id,
            "MATRIX_DEVICE_ID": identity.device_id, "MATRIX_ACCESS_TOKEN": identity.access_token,
            "MATRIX_PICKLE_KEY": PICKLE_KEY, "MATRIX_ROOM": server.room_id,
        }
        database = root / "inbox.db"
        config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(database)),
            engine=EngineConfig(shutdown_grace_seconds=3),
            retry=RetryConfig(base_delay_seconds=1, max_delay_seconds=1),
            sources=(SourceConfig(
                id="top10", plugin="loopback_polymarket", interval_seconds=1, timeout_seconds=4,
                options={"endpoint": gamma.endpoint},
            ),),
            clients=(ClientConfig(id="matrix", plugin="matrix_e2ee", options={
                "crypto_store_path": str(root / "crypto"), "timeout_seconds": 4,
            }),),
            targets=(TargetConfig(id="room", client_id="matrix",
                                  destination={"url_env": "MATRIX_ROOM"}),),
            routes=(RouteConfig(id="digest", source_ids=("top10",), target_ids=("room",)),),
        )
        path = root / "relay.json"
        path.write_text(config.model_dump_json(), encoding="utf-8")
        rules = json.dumps(routing_snapshot_payload(config).model_dump(mode="json"),
                           sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        snapshot = RoutingSnapshot(sha256(rules.encode()).hexdigest(), rules)
        yield PipelineFixture(root, path, database, snapshot, environment, (
            identity.access_token, PICKLE_KEY, server.url, gamma.endpoint, BODY_CANARY,
            DETAIL_CANARY, "fixture:", "plaintext_room",
        ))
