import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    EngineConfig,
    ProcessorConfig,
    RelayConfig,
    RouteCondition,
    RouteConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
    WorkerConfig,
)
from tests.manual.entry_point_fixture import SourceEntryPoint
from tests.manual.loopback_http import HttpsFeed
from tests.manual.loopback_ws import WssFeed
from tests.manual.receipt_sink import ReceiptSink


@dataclass(frozen=True, slots=True)
class LoopbackConfiguration:
    path: Path
    database: Path
    http: HttpsFeed
    ws: WssFeed
    sinks: tuple[ReceiptSink, ReceiptSink]

    def environment(self, entry: SourceEntryPoint, relay_path: Path) -> dict[str, str]:
        selected = entry.environment(
            relay_path, https_ca=self.http.certificate_path, wss_ca=self.ws.server.certificate_path,
        )
        return {
            "PATH": os.defpath,
            "PYTHONPATH": selected["PYTHONPATH"],
            "PYTHONUNBUFFERED": "1",
            "PYTHONNOUSERSITE": "1",
            "PHASE7_RELAY_PATH": str(relay_path.resolve()),
            "LOOPBACK_HTTP_CA": selected["LOOPBACK_HTTP_CA"],
            "SSL_CERT_FILE": selected["SSL_CERT_FILE"],
            "PHASE7_FIRST_URL": self.sinks[0].url,
            "PHASE7_SECOND_URL": self.sinks[1].url,
        }


@contextmanager
def loopback_configuration(
    http: HttpsFeed, ws: WssFeed, sinks: tuple[ReceiptSink, ReceiptSink], *,
    shutdown_grace_seconds: int = 3,
) -> Iterator[LoopbackConfiguration]:
    with TemporaryDirectory(prefix="phase7-config-") as directory:
        path = Path(directory) / "relay.yaml"
        database = Path(directory) / "engine.sqlite3"
        config = RelayConfig(
            schema_version=1,
            engine=EngineConfig(
                max_event_bytes=1024, max_batch_events=100,
                shutdown_grace_seconds=shutdown_grace_seconds,
            ),
            storage=StorageConfig(sqlite_path=str(database)),
            workers=WorkerConfig(backlog_soft_limit=50000, backlog_hard_limit=60000),
            sources=(
                SourceConfig(id="feed", plugin="loopback_http", interval_seconds=1,
                             options=http.options().model_dump(mode="json")),
                SourceConfig(id="stream", plugin="ws_json", interval_seconds=1,
                             options=ws.options().model_dump(mode="json")),
            ),
            clients=(ClientConfig(id="notices", plugin="apprise", options={"timeout_seconds": 3}),),
            targets=(
                TargetConfig(id="first", client_id="notices",
                             destination={"url_env": "PHASE7_FIRST_URL"}),
                TargetConfig(id="second", client_id="notices",
                             destination={"url_env": "PHASE7_SECOND_URL"}),
            ),
            routes=(RouteConfig(
                id="receipts", source_ids=("feed", "stream"),
                when=RouteCondition(content_kind="json"),
                processors=(ProcessorConfig(
                    plugin="json_to_text", options={"template": "{receipt}"},
                ),),
                target_ids=("first", "second"),
            ),),
        )
        path.write_text(yaml.safe_dump(config.model_dump(mode="json")), encoding="utf-8")
        yield LoopbackConfiguration(path, database, http, ws, sinks)
