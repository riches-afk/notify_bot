from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from stat import S_IMODE
from typing import Literal

from pydantic import BaseModel, ConfigDict

from relay_engine.domain.diagnostics import DiagnosticOutcome, DiagnosticReason
from relay_engine.domain.models import JsonValue
from tests.manual.cli_process import PythonChild
from tests.manual.logging_fixture import CURSOR_CANARY, LoggingFixture
from tests.manual.phase7_control_io import BODY_CANARY, JSON_RECORD, rows


class DebugRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    timestamp_utc: str
    timestamp_ms: int
    level: Literal["DEBUG"]
    component: str
    run_id: str
    source_id: str | None
    event_id: str | None
    route_id: str | None
    target_id: str | None
    delivery_id: str | None
    processor_id: str | None
    attempt_no: int | None
    stage: str
    outcome: DiagnosticOutcome
    reason: DiagnosticReason | None
    duration_ms: int | None
    item_count: int | None
    byte_count: int | None
    content_kind: str | None
    changed: bool | None


class ReportRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")
    level: str
    component: str
    phase: str | None = None
    operation: str | None = None
    error_code: str | None = None
    affected: int | None = None
    event_id: str | None = None
    delivery_id: str | None = None
    target_id: str | None = None
    attempt_no: int | None = None


@dataclass(frozen=True, slots=True)
class LogBundle:
    raw: bytes
    debug: tuple[DebugRecord, ...]
    reports: tuple[ReportRecord, ...]

    @property
    def run_id(self) -> str:
        identities = {record.run_id for record in self.debug}
        assert len(identities) == 1, "diagnostics mixed Runtime run IDs"
        return identities.pop()


@dataclass(frozen=True, slots=True)
class DebugEvidence:
    first: LogBundle
    resumed: LogBundle
    durable_attempts: int
    wire_attempts: int
    failure_acknowledgements: int


def private_output(raw: bytes, canaries: tuple[str, ...]) -> None:
    assert not any(value.encode() in raw for value in canaries), "private logging output"


def file_records(logfile: Path, offset: int) -> Iterator[dict[str, JsonValue]]:
    if not logfile.exists():
        return
    with logfile.open("rb") as stream:
        stream.seek(offset)
        for line in stream:
            if line.endswith(b"\n"):
                yield JSON_RECORD.validate_json(line)


def collect_logs(
    child: PythonChild, fixture: LoggingFixture, logfile: Path, *, prefix: bytes,
) -> LogBundle:
    stdout, stderr = child.stdout_path.read_bytes(), child.stderr_path.read_bytes()
    content = logfile.read_bytes()
    for raw in (stdout, stderr, content):
        private_output(raw, fixture.canaries)
    assert stdout == b"", "daemon wrote unexpected stdout"
    assert stderr == b"", "file-only daemon wrote unexpected stderr"
    assert S_IMODE(logfile.stat().st_mode) == 0o600, "log file permissions"
    assert content.startswith(prefix), "existing log prefix changed"
    raw = content[len(prefix):]
    assert raw.endswith(b"\n"), "incomplete JSON log record"
    reports: list[ReportRecord] = []
    debug: list[DebugRecord] = []
    for line in raw.splitlines():
        record = JSON_RECORD.validate_json(line)
        if "stage" in record or "run_id" in record:
            assert len(line) + 1 <= 4096, "diagnostic exceeded bound"
            debug.append(DebugRecord.model_validate_json(line))
        else:
            report = ReportRecord.model_validate(record)
            assert report.level != "DEBUG" or (
                report.component == "repository" and report.operation == "recover_expired_claims"
                and report.affected == 0
            ), "unexpected non-diagnostic DEBUG report"
            reports.append(report)
    assert {item.phase for item in reports if item.phase is not None} == {
        "starting", "running", "stopping", "stopped",
    }, "daemon lifecycle was incomplete"
    return LogBundle(raw, tuple(debug), tuple(reports))


def verify_hot_stages(bundle: LogBundle, database: Path) -> None:
    records = bundle.debug
    assert bundle.run_id, "missing Runtime run ID"
    expected = {
        ("acquisition", "fetch"), ("acquisition", "connect"), ("acquisition", "frame"),
        ("ingest", "admit"), ("ingest", "commit"), ("routing", "snapshot"),
        ("routing", "route"), ("routing", "processor"), ("routing", "fanout"),
        ("delivery", "admission"), ("delivery", "claim"), ("delivery", "send"),
        ("delivery", "settle"), ("lifecycle", "admission_closed"), ("lifecycle", "drained"),
    }
    assert expected <= {(item.component, item.stage) for item in records}, "missing hot stage"
    assert {item.stage for item in records if item.component == "lifecycle"} == {
        "beginning", "configuration", "session", "preflight", "running", "stopping",
        "admission_closed", "cleanup", "drained",
    }, "normal Runtime lifecycle diagnostics were incomplete"
    for component, stage in (("acquisition", "fetch"), ("acquisition", "frame"),
                             ("ingest", "commit"), ("routing", "route"),
                             ("delivery", "claim"), ("delivery", "send"),
                             ("delivery", "settle"), ("lifecycle", "drained")):
        measured = [item for item in records if (item.component, item.stage) == (component, stage)
                    and item.outcome in ("succeeded", "unknown")]
        assert measured and all(item.duration_ms is not None and item.duration_ms >= 0
                                for item in measured), "unmeasured hot stage"
    assert any(item.stage == "send" and item.duration_ms is not None and item.duration_ms > 0
               for item in records), "send latency was not measured"
    processors = [item for item in records if item.stage == "processor"]
    assert len(processors) == 2 and all(
        item.route_id == "receipts" and item.processor_id == "processor-1"
        and item.changed is True and item.content_kind == "text" for item in processors
    ), "processor decision missing or inaccurate"
    for source in ("feed", "stream"):
        assert any(item.component == "ingest" and item.stage == "commit"
                   and item.outcome == "succeeded" and item.item_count == 1
                   and item.source_id == source for item in records), "source commit missing"
    identities = rows(database, "SELECT id, event_id, route_id, target_id FROM deliveries")
    for item in records:
        if item.stage in ("send", "settle"):
            assert (item.delivery_id, item.event_id, item.route_id, item.target_id) in identities, (
                "diagnostic correlation disagrees with durable delivery"
            )
            assert item.attempt_no == 1, "incorrect attempt correlation"
        instant = datetime.fromisoformat(item.timestamp_utc)
        assert instant.tzinfo == UTC and round(instant.timestamp() * 1000) == item.timestamp_ms, (
            "diagnostic timestamp mismatch"
        )


def verify_failure(bundle: LogBundle) -> frozenset[str]:
    failures = [item for item in bundle.debug if item.stage == "send" and item.outcome == "unknown"]
    assert len(failures) == 2 and all(item.reason == "destination" and item.target_id == "second"
                                      for item in failures), "expected uncertain send missing"
    identities = frozenset(item.delivery_id for item in failures if item.delivery_id is not None)
    acknowledgements = [item for item in bundle.debug if item.stage == "settle"
                        and item.reason == "destination" and item.outcome == "succeeded"]
    assert {item.delivery_id for item in acknowledgements} == identities, "missing failure ACK"
    assert len(acknowledgements) == 2 and all(
        item.changed is True and item.delivery_id in identities for item in acknowledgements
    ), "failure settlement was not acknowledged"
    reports = [item for item in bundle.reports if item.operation == "finish_failure"]
    assert {item.delivery_id for item in reports} == identities, "missing failure report"
    assert len(reports) == 2 and all(
        item.error_code == "send_unknown" and item.affected == 1
        and item.delivery_id in identities for item in reports
    ), "expected safe failure code missing"
    assert not any(item.stage == "send" and item.outcome == "succeeded"
                   and item.delivery_id in identities for item in bundle.debug), (
        "uncertain send was reported successful"
    )
    return identities


def verify_durable(fixture: LoggingFixture, *, failed: bool, resumed: bool = False) -> None:
    database = fixture.config.database
    expected = (("first", "succeeded", 2), ("second", "dead" if failed else "succeeded", 2))
    assert rows(database, "SELECT target_id, status, COUNT(*) FROM deliveries "
                "GROUP BY target_id, status ORDER BY target_id") == expected, "delivery state"
    assert rows(database, "SELECT source_id, external_id, status FROM incoming_events "
                "ORDER BY source_id") == (("feed", "http-00000", "routed"),
                                          ("stream", "ws-00000", "routed")), "event identity"
    assert rows(database, "SELECT COUNT(*) FROM incoming_events WHERE instr(payload_json, ?) > 0",
                (BODY_CANARY,)) == ((2,),), "private body did not reach inbox"
    assert rows(database, "SELECT checkpoint_json FROM source_state WHERE source_id='feed'") == (
        (f'"{CURSOR_CANARY}"',),
    ), "private checkpoint did not commit"
    assert rows(database, "SELECT outcome, error_code, COUNT(*) FROM delivery_attempts "
                "GROUP BY outcome, error_code ORDER BY outcome") == (
        (("success", None, 4), ("unknown", "send_unknown", 2)) if resumed else
        (("success", None, 2), ("unknown", "send_unknown", 2)) if failed else
        (("success", None, 4),)
    ), "attempt history disagrees with controlled wire outcome"
    assert rows(database, "SELECT COUNT(*) FROM delivery_attempts "
                "WHERE finished_at_ms IS NULL") == (
        (0,),
    ), "unfinished durable attempt"
    assert rows(database, "SELECT COUNT(*) FROM deliveries "
                "WHERE remote_message_id IS NOT NULL") == (
        (0,),
    ), "Apprise fabricated remote identity"
    for receipt in ("http-00000", "ws-00000"):
        assert fixture.ledger.attempts(receipt, "first") == 1, "successful sibling resent"
        assert fixture.ledger.attempts(receipt, "second") == (2 if resumed else 1), "wire attempts"
    counts = fixture.ledger.counts()
    assert (counts.attempts, counts.deliveries, counts.receipts) == (
        6 if resumed else 4, 4, 2,
    ), "unexpected wire identities or attempts"
