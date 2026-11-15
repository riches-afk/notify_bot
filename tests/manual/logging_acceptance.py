import argparse
import asyncio
import json
import signal
import sqlite3
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from relay_engine.infrastructure.config_schema import RelayConfig
from tests.manual.cli_process import ChildLimits, python_child, relay_command
from tests.manual.logging_checks import (
    DebugEvidence,
    LogBundle,
    collect_logs,
    file_records,
    private_output,
    verify_durable,
    verify_failure,
    verify_hot_stages,
)
from tests.manual.logging_fixture import LoggingFixture, logging_fixture
from tests.manual.phase7_control_io import CommandResult, rows, wait_condition


class LoggingReport(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    result: str = "PASS"
    debug_run_ids: tuple[str, str]
    debug_records: tuple[int, int]
    info_debug_records: int
    failure_acknowledgements: int
    durable_attempts_after_resume: int
    wire_attempts_after_resume: int
    info_deliveries: int
    normal_sigterm_exits: int
    cold_commands: int


class _Letter(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")
    id: str
    origin_id: str
    reason_code: str


_LETTERS: Final = TypeAdapter(tuple[_Letter, ...])


async def command(fixture: LoggingFixture, arguments: tuple[str, ...]) -> CommandResult:
    async with python_child(
        ("-m", "relay_engine", *arguments, "-c", str(fixture.config.path)),
        cwd=fixture.config.path.parent, environment=fixture.environment,
        limits=ChildLimits(deadline_seconds=15, shutdown_seconds=15),
    ) as child:
        async with asyncio.timeout(15):
            code = await child.wait()
        stdout, stderr = child.stdout_path.read_bytes(), child.stderr_path.read_bytes()
        private_output(stdout + stderr, fixture.canaries)
        assert not child.forced_kill and not child.deadline_expired, "cold command timed out"
        assert code == 0 and stderr == b"", "cold command failed"
        return CommandResult(code, stdout, stderr)


async def drive(fixture: LoggingFixture, config: RelayConfig, *, failed: bool) -> LogBundle:
    fixture.write(config)
    assert config.engine.log_file is not None, "logging scenario needs a file"
    logfile = Path(config.engine.log_file)
    prefix = (await asyncio.to_thread(logfile.read_bytes)
              if await asyncio.to_thread(logfile.exists) else b"")
    async with python_child(
        relay_command(fixture.config.path), cwd=fixture.config.path.parent,
        environment=fixture.environment,
        limits=ChildLimits(deadline_seconds=30, shutdown_seconds=15),
    ) as child:
        await wait_condition(child, lambda: any(
            record.get("phase") == "running" for record in file_records(logfile, len(prefix))
        ))
        expected = (("first", "succeeded", 2), ("second", "dead" if failed else "succeeded", 2))
        await wait_condition(child, lambda: rows(fixture.config.database,
            "SELECT target_id, status, COUNT(*) FROM deliveries "
            "GROUP BY target_id, status ORDER BY target_id") == expected
            and fixture.http.cursor_seen)
        child.send_signal(signal.SIGTERM)
        async with asyncio.timeout(15):
            assert await child.wait() == 0, "SIGTERM did not drain normally"
        assert child.signals_sent == 1 and not (
            child.forced_kill or child.deadline_expired or child.unexpected_exit
        ), "daemon needed forced termination"
        bundle = await asyncio.to_thread(collect_logs, child, fixture, logfile, prefix=prefix)
        assert await asyncio.to_thread(logfile.read_bytes) == prefix + bundle.raw, (
            "file append diverged"
        )
    assert fixture.http.header_seen and fixture.wire.websocket_headers and all(
        fixture.wire.websocket_headers
    ), "private headers were not received over TLS"
    return bundle


def retain(output_dir: Path | None, name: str, data: bytes) -> None:
    if output_dir is not None:
        with (output_dir / name).open("xb") as stream:
            (output_dir / name).chmod(0o600)
            stream.write(data)


async def debug_scenario(relay_path: Path, output_dir: Path | None) -> DebugEvidence:
    async with logging_fixture(relay_path) as fixture:
        logfile = fixture.config.path.parent / "debug.jsonl"
        config = fixture.initial.model_copy(update={
            "engine": fixture.initial.engine.model_copy(update={
                "log_level": "DEBUG", "log_file": str(logfile),
            }),
        })
        fixture.config.sinks[1].status = 500
        first = await drive(fixture, config, failed=True)
        verify_hot_stages(first, fixture.config.database)
        failed_ids = verify_failure(first)
        verify_durable(fixture, failed=True)
        original_ids = rows(fixture.config.database,
                            "SELECT id, event_id FROM deliveries ORDER BY id")
        before = logfile.read_bytes()
        listing = await command(fixture, ("dlq", "list"))
        letters = _LETTERS.validate_json(listing.stdout)
        assert len(letters) == 2 and {letter.origin_id for letter in letters} == failed_ids, (
            "DLQ inspection disagreed with durable failures"
        )
        assert all(letter.reason_code == "send_unknown" for letter in letters), "DLQ failure code"
        assert logfile.read_bytes() == before, "cold inspection appended a log"
        absent = logfile.with_name("cold-must-not-exist.jsonl")
        fixture.write(config.model_copy(update={
            "engine": config.engine.model_copy(update={"log_file": str(absent)}),
        }))
        await command(fixture, ("queue", "list"))
        assert not absent.exists(), "cold inspection created a log"
        fixture.write(config)
        for letter in letters:
            await command(fixture, ("dlq", "requeue", letter.id))
        fixture.config.sinks[1].status = 200
        second = await drive(fixture, config, failed=False)
        verify_durable(fixture, failed=False, resumed=True)
        assert rows(fixture.config.database, "SELECT id, event_id FROM deliveries ORDER BY id") == (
            original_ids
        ), "restart replaced delivery identities"
        assert first.run_id != second.run_id, "Runtime run ID was reused"
        sends = [item for item in second.debug if item.stage == "send"
                 and item.outcome == "succeeded"]
        assert len(sends) == 2 and {item.delivery_id for item in sends} == failed_ids, (
            "restart correlation lost or successful sibling resent"
        )
        first_identity = {(item.delivery_id, item.event_id, item.route_id, item.target_id)
                          for item in first.debug if item.stage == "send"}
        assert all(item.attempt_no == 2 and (item.delivery_id, item.event_id, item.route_id,
                   item.target_id) in first_identity for item in sends), "cross-run correlation"
        assert any(item.component == "ingest" and item.reason == "duplicate"
                   for item in second.debug), "WSS replay did not deduplicate"
        assert logfile.read_bytes() == first.raw + second.raw, (
            "restart did not append exact records"
        )
        retain(output_dir, "debug-first.jsonl", first.raw)
        retain(output_dir, "debug-resumed.jsonl", second.raw)
        attempts = rows(fixture.config.database, "SELECT COUNT(*) FROM delivery_attempts")[0][0]
        assert isinstance(attempts, int), "attempt count was not an integer"
        return DebugEvidence(first, second, attempts, fixture.ledger.counts().attempts,
                             len(failed_ids))


async def run_logging_acceptance(
    relay_path: Path, output_dir: Path | None = None,
) -> LoggingReport:
    assert (relay_path / "relay_engine").is_dir(), "invalid relay import root"
    if output_dir is not None:
        await asyncio.to_thread(output_dir.mkdir, mode=0o700, exist_ok=True)
    debug = await debug_scenario(relay_path, output_dir)
    async with logging_fixture(relay_path) as fixture:
        config = fixture.initial.model_copy(update={
            "engine": fixture.initial.engine.model_copy(update={
                "log_level": "INFO", "log_file": str(fixture.config.path.parent / "info.jsonl"),
            }),
        })
        info = await drive(fixture, config, failed=False)
        verify_durable(fixture, failed=False)
        assert info.debug == (), "INFO emitted DEBUG records"
        delivered = rows(fixture.config.database,
                         "SELECT COUNT(*) FROM deliveries WHERE status='succeeded'")[0][0]
        assert isinstance(delivered, int), "delivery count was not an integer"
        retain(output_dir, "info.jsonl", info.raw)
    report = LoggingReport(
        debug_run_ids=(debug.first.run_id, debug.resumed.run_id),
        debug_records=(len(debug.first.debug), len(debug.resumed.debug)),
        info_debug_records=len(info.debug),
        failure_acknowledgements=debug.failure_acknowledgements,
        durable_attempts_after_resume=debug.durable_attempts,
        wire_attempts_after_resume=debug.wire_attempts, info_deliveries=delivered,
        normal_sigterm_exits=3, cold_commands=2,
    )
    retain(output_dir, "summary.json", report.model_dump_json().encode() + b"\n")
    return report


class _Arguments(argparse.Namespace):
    relay_path: Path
    output_dir: Path | None


def main() -> int:
    parser = argparse.ArgumentParser(description="Real-CLI loopback logging acceptance.")
    parser.add_argument("--relay-path", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    arguments = parser.parse_args(namespace=_Arguments())
    try:
        report = asyncio.run(run_logging_acceptance(
            arguments.relay_path.resolve(), arguments.output_dir,
        ))
    except (AssertionError, OSError, sqlite3.Error, ValidationError, TimeoutError):
        print(json.dumps({"result": "FAIL", "code": "logging_acceptance"}))
        return 1
    print(report.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
