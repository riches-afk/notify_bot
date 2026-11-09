import asyncio
import os
import signal
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import TypeAdapter

from relay_engine.domain.models import JsonValue
from relay_engine.domain.operations import StatusReport
from relay_engine.infrastructure.config_schema import RelayConfig
from tests.manual.cli_process import ChildLimits, PythonChild, python_child, relay_command
from tests.manual.entry_point_fixture import SourceEntryPoint, source_entry_point
from tests.manual.loopback_config import LoopbackConfiguration, loopback_configuration
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan, FeedKind
from tests.manual.loopback_ws import websocket_feed
from tests.manual.phase7_control_io import (
    BODY_CANARY,
    HEADER_CANARY,
    PATH_CANARY,
    CommandResult,
    ControlReport,
    log_records,
    rows,
    scan_private_output,
    wait_condition,
)
from tests.manual.receipt_ledger import ReceiptLedger
from tests.manual.receipt_ledger import receipt_ledger as open_receipt_ledger
from tests.manual.receipt_sink import receipt_sink
from tests.manual.workload_stages import StageGate


class PrivatePlan(EventPlan):
    def record(self, kind: FeedKind, index: int) -> dict[str, JsonValue]:
        original = super().record(kind, index)
        return {"id": original["id"], "body": {
            "receipt": original["id"], "private": BODY_CANARY,
        }}


class RejectedFramePlan(PrivatePlan):
    def frame(self, index: int) -> str:
        if index == 0:
            return f'{{"id":37,"body":{{"private":"{BODY_CANARY}"}}}}'
        return super().frame(index)


def descriptor_targets() -> Iterator[str]:
    for entry in Path("/proc/self/fd").iterdir():
        try:
            yield os.readlink(entry)
        except FileNotFoundError:
            continue


@dataclass(frozen=True, slots=True)
class ControlFixture:
    config: LoopbackConfiguration
    entry: SourceEntryPoint
    ledger: ReceiptLedger
    environment: dict[str, str]
    stage: StageGate

    @property
    def canaries(self) -> tuple[str, ...]:
        return (HEADER_CANARY, BODY_CANARY, PATH_CANARY, "synthetic-token", "https://", "wss://",
                "json://", "http://", self.environment["PHASE7_FIRST_URL"],
                self.environment["PHASE7_SECOND_URL"])

    @property
    def database(self) -> Path:
        return Path(self.read_config().storage.sqlite_path)

    def read_config(self) -> RelayConfig:
        document = self.config.path.read_text(encoding="utf-8")
        return RelayConfig.model_validate(yaml.safe_load(document))

    def write_config(self, config: RelayConfig) -> None:
        checked = RelayConfig.model_validate(config.model_dump(mode="json"))
        self.config.path.write_text(
            yaml.safe_dump(checked.model_dump(mode="json")), encoding="utf-8",
        )

    @asynccontextmanager
    async def running(self) -> AsyncIterator[PythonChild]:
        async with python_child(
            relay_command(self.config.path), cwd=self.entry.path, environment=self.environment,
            limits=ChildLimits(deadline_seconds=60, shutdown_seconds=15),
        ) as child:
            try:
                await wait_condition(child, lambda: any(
                    record.get("phase") == "running" for record in log_records(child)
                ))
                self.stage.publish_through(self.config.ws.producer.plan.total)
                yield child
            finally:
                scan_private_output(child, self.canaries)
                if child.returncode is not None:
                    tuple(log_records(child))
        assert not child.forced_kill and not child.deadline_expired, "fixture forced termination"
        assert not await asyncio.to_thread(Path(f"/proc/{child.pid}").exists)

    async def command(self, arguments: tuple[str, ...]) -> CommandResult:
        async with python_child(
            ("-m", "relay_engine", *arguments, "-c", str(self.config.path)), cwd=self.entry.path,
            environment=self.environment,
            limits=ChildLimits(deadline_seconds=10, shutdown_seconds=15),
        ) as child:
            code = await child.wait()
            scan_private_output(child, self.canaries)
            output = CommandResult(
                code, child.stdout_path.read_bytes(), child.stderr_path.read_bytes(),
            )
        assert not child.forced_kill and not child.deadline_expired
        return output

    async def status(self, *, health: bool = False) -> StatusReport:
        output = await self.command(("health" if health else "status",))
        report = TypeAdapter(StatusReport).validate_json(output.stdout, strict=True)
        assert output.returncode == int(health and not report.healthy)
        assert output.stderr == b""
        return report

    async def stop(self, child: PythonChild) -> int:
        child.send_signal(signal.SIGTERM)
        result = await child.wait()
        scan_private_output(child, self.canaries)
        assert result == 0
        return result

    def report(self, name: str, children: tuple[PythonChild, ...]) -> ControlReport:
        first, second = self.ledger.counts("first"), self.ledger.counts("second")
        counts = rows(self.database, "SELECT COUNT(*) FROM incoming_events")[0][0]
        successes = rows(self.database, "SELECT COUNT(*) FROM deliveries WHERE status='succeeded'")
        assert type(counts) is int and type(successes[0][0]) is int
        codes = tuple(child.returncode for child in children)
        assert all(code is not None for code in codes)
        return ControlReport(
            name, counts, successes[0][0], self.ledger.counts().receipts,
            first.attempts, second.attempts,
            tuple(code for code in codes if code is not None),
            sum(child.signals_sent for child in children), codes.count(-signal.SIGKILL),
        )


@asynccontextmanager
async def control_fixture(
    relay_path: Path, *, rejected_frame: bool = False, grace_seconds: int = 3,
) -> AsyncIterator[ControlFixture]:
    before = asyncio.all_tasks()
    plan = RejectedFramePlan(total=2) if rejected_frame else PrivatePlan(total=1)
    stage = StageGate(0)
    async with websocket_feed(plan, stage_gate=stage) as websocket:
        with (source_entry_point() as entry,
              https_feed(PrivatePlan(total=1), stage_gate=stage) as http,
              open_receipt_ledger() as ledger, receipt_sink(ledger, "first") as first,
              receipt_sink(ledger, "second") as second,
              loopback_configuration(http, websocket, (first, second),
                                     shutdown_grace_seconds=grace_seconds) as config):
            environment = config.environment(entry, relay_path)
            environment["PHASE7_CONTROL_SECRET"] = HEADER_CANARY
            for key in ("PHASE7_FIRST_URL", "PHASE7_SECOND_URL"):
                environment[key] = environment[key].replace("synthetic-token", PATH_CANARY)
            fixture = ControlFixture(config, entry, ledger, environment, stage)
            parsed = fixture.read_config()
            fixture.write_config(parsed.model_copy(update={
                "engine": parsed.engine.model_copy(update={"log_level": "DEBUG"}),
                "clients": (parsed.clients[0].model_copy(update={
                    "options": {"timeout_seconds": 5},
                }),),
                "sources": tuple(source.model_copy(update={"options": source.options | {
                    "headers": {"X-Control-Secret": "${ENV:PHASE7_CONTROL_SECRET}"},
                }}) for source in parsed.sources),
            }))
            owned_roots = (str(config.path.parent), str(entry.path), str(ledger.path.parent))
            try:
                yield fixture
            finally:
                second.gate.release.set()
                first.gate.release.set()
    assert asyncio.all_tasks() == before, "parent-owned task survived control fixture"
    for server in (http, first, second):
        assert not server.thread.is_alive() and server.fileno() == -1
        assert server.error_count == 0, "bounded fixture server error"
    assert not any(root in target for target in descriptor_targets() for root in owned_roots)
