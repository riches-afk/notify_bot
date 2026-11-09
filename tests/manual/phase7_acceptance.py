import argparse
import asyncio
import json
import signal
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from pydantic import ValidationError

from tests.manual.cli_process import ChildLimits, python_child, relay_command
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.loopback_config import loopback_configuration
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed
from tests.manual.phase7_acceptance_checks import StageVerifier, cli_status, failure_tails
from tests.manual.phase7_acceptance_models import (
    AcceptanceEvidence,
    AcceptanceFailure,
    AcceptanceOptions,
    AcceptanceReport,
)
from tests.manual.phase7_acceptance_origins import read_origin_receipts
from tests.manual.phase7_acceptance_reconcile import reconcile
from tests.manual.receipt_ledger import receipt_ledger
from tests.manual.receipt_sink import receipt_sink
from tests.manual.workload_stages import StageGate


@asynccontextmanager
async def acceptance_evidence(options: AcceptanceOptions) -> AsyncIterator[AcceptanceEvidence]:
    if not (options.relay_path / "relay_engine").is_dir():
        raise AcceptanceFailure("artifact_root")
    gate = StageGate(options.first_per_source)
    plan = EventPlan(total=options.events_per_source, padding_bytes=768)
    with (
        source_entry_point() as entry,
        https_feed(plan, stage_gate=gate) as http,
        receipt_ledger() as ledger,
        receipt_sink(ledger, "first") as first_sink,
        receipt_sink(ledger, "second") as second_sink,
    ):
        async with websocket_feed(plan, stage_gate=gate) as ws:
            with loopback_configuration(http, ws, (first_sink, second_sink)) as config:
                environment = config.environment(entry, options.relay_path)
                origin_path = config.path.parent / "origins.json"
                environment["PHASE7_ORIGIN_RECEIPT"] = str(origin_path)
                verifier = StageVerifier(config, environment)
                limits = ChildLimits(deadline_seconds=options.deadline_seconds)
                async with python_child(
                    relay_command(config.path), cwd=config.path.parent,
                    environment=environment, limits=limits,
                ) as child:
                    try:
                        first, _ = await verifier.wait(child, options.first_per_source)
                        rss_first = child.rss.record_drained("first")
                        gate.publish_through(options.events_per_source)
                        final, status = await verifier.wait(child, options.events_per_source)
                        rss_final = child.rss.record_drained("final")
                        child.ensure_running()
                        child.send_signal(signal.SIGTERM)
                        async with asyncio.timeout(limits.shutdown_seconds):
                            returncode = await child.wait()
                    except AcceptanceFailure as caught:
                        failure_tails(child, caught)
                        raise
                    except TimeoutError:
                        failure = AcceptanceFailure("deadline")
                        failure_tails(child, failure)
                        raise failure from None
                    except AssertionError:
                        failure = AcceptanceFailure("child_exit")
                        failure_tails(child, failure)
                        raise failure from None
                if (returncode != 0 or child.forced_kill or child.deadline_expired
                        or child.unexpected_exit or child.signals_sent != 1):
                    failure = AcceptanceFailure("child_exit")
                    failure_tails(child, failure)
                    raise failure
                if (child.rss.peak_bytes > 512 * 1024 * 1024
                        or rss_final.rss_bytes - rss_first.rss_bytes > 32 * 1024 * 1024
                        or child.elapsed_seconds > options.deadline_seconds):
                    raise AcceptanceFailure("rss_budget")
                created, origins = read_origin_receipts(origin_path, options.relay_path, child.pid)
                cold = await cli_status(config, environment, cold=True)
                if cold.healthy or cold.runtime is not None:
                    raise AcceptanceFailure("cold_health")
                if any(server.error_count or server.handler_errors
                       for server in (http, first_sink, second_sink)):
                    raise AcceptanceFailure("fixture_errors")
                final = await asyncio.to_thread(
                    reconcile, config.database, ledger.path, options.events_per_source,
                )
                runtime = status.runtime
                if runtime is None:
                    raise AcceptanceFailure("source_status")
                report = AcceptanceReport(
                    scope=("declared_10000" if options.events_per_source == 5000
                           and options.first_per_source == 1000 else "small"),
                    events_per_source=options.events_per_source,
                    first_per_source=options.first_per_source,
                    deadline_seconds=options.deadline_seconds, first=first, final=final,
                    rss_first=rss_first, rss_final=rss_final, rss_peak_bytes=child.rss.peak_bytes,
                    rss_growth_bytes=rss_final.rss_bytes - rss_first.rss_bytes,
                    rss_samples=child.rss.samples_taken, elapsed_seconds=child.elapsed_seconds,
                    returncode=returncode, signals_sent=child.signals_sent,
                    forced_kill=child.forced_kill, deadline_expired=child.deadline_expired,
                    unexpected_exit=child.unexpected_exit, cold_healthy=cold.healthy,
                    sources=runtime.telemetry.sources, sidecar_run_id=runtime.run_id,
                    sidecar_config_hash=runtime.config_hash,
                    created_origins=created, origins=origins,
                    http_generated=http.generated_events, websocket_wire_frames=ws.producer.sent,
                    sdk_wire_attempts=first_sink.request_count + second_sink.request_count,
                )
                yield AcceptanceEvidence(config.database, ledger.path, report)


async def run_acceptance(options: AcceptanceOptions) -> AcceptanceReport:
    async with acceptance_evidence(options) as evidence:
        return evidence.report


class _Arguments(argparse.Namespace):
    relay_path: Path
    events_per_source: int
    first_per_source: int
    deadline_seconds: float


def main() -> int:
    parser = argparse.ArgumentParser(description="Staged loopback real-CLI acceptance, not a soak.")
    parser.add_argument("--relay-path", type=Path, required=True)
    parser.add_argument("--events-per-source", type=int, default=5000)
    parser.add_argument("--first-per-source", type=int, default=1000)
    parser.add_argument("--deadline-seconds", type=float, default=1800)
    arguments = parser.parse_args(namespace=_Arguments())
    try:
        options = AcceptanceOptions(
            relay_path=arguments.relay_path.resolve(),
            events_per_source=arguments.events_per_source,
            first_per_source=arguments.first_per_source,
            deadline_seconds=arguments.deadline_seconds,
        )
        report = asyncio.run(run_acceptance(options))
    except AcceptanceFailure as failure:
        print(json.dumps({"result": "FAIL", "code": failure.code,
                          "stdout_tail": failure.stdout_tail, "stderr_tail": failure.stderr_tail}))
        return 1
    except (OSError, sqlite3.Error):
        print(json.dumps({"result": "FAIL", "code": "io"}))
        return 1
    except ValidationError:
        print(json.dumps({"result": "FAIL", "code": "validation"}))
        return 1
    print(report.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
