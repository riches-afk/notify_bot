import argparse
import asyncio
import json
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server
from tests.manual.phase7_acceptance_models import AcceptanceFailure
from tests.manual.phase7_control_io import rows
from tests.manual.polymarket_matrix_fixture import pipeline_fixture
from tests.manual.polymarket_matrix_gamma import gamma_feed
from tests.manual.polymarket_matrix_process import AcceptanceError, CliDriver, DaemonExit, Origins
from tests.manual.polymarket_matrix_scenario import Providers, Scenario
from tests.manual.polymarket_matrix_trace import matrix_trace


class AcceptanceOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    relay_path: Path
    deadline_seconds: float = Field(default=90, gt=0, le=600, allow_inf_nan=False)


class Counts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    events: int
    deliveries: int
    attempts: int
    decrypted: int
    room_requests: int
    room_events: int
    keyshare_requests: int
    gamma_requests: int
    dlq_requeued: int


class AcceptanceReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    result: Literal["PASS"] = "PASS"
    scope: Literal["loopback_small"] = "loopback_small"
    counts: Counts
    checks: tuple[str, ...]
    origins: tuple[Origins, ...]
    daemons: tuple[DaemonExit, ...]
    operator_exit_codes: tuple[int, ...]
    body_sha256: tuple[str, ...]
    snapshot_sha256: str
    checkpoint_revisions: tuple[int, ...]
    elapsed_seconds: float


async def run_acceptance(options: AcceptanceOptions) -> AcceptanceReport:
    if not (options.relay_path / "relay_engine" / "__main__.py").is_file():
        raise AcceptanceError("artifact_root")
    started = monotonic()
    previous_umask = os.umask(0o077)
    try:
        async with asyncio.timeout(options.deadline_seconds), gamma_feed() as gamma:
            with matrix_logging_scope():
                async with matrix_server() as server:
                    with pipeline_fixture(options.relay_path, gamma, server) as fixture:
                        identity = server.provision("receiver", "RECEIVER")
                        with TemporaryDirectory(prefix="polymarket-receiver-") as directory:
                            async with matrix_peer(server, identity, Path(directory)) as receiver:
                                with matrix_trace(server) as trace:
                                    driver = CliDriver(
                                        fixture, options.relay_path, options.deadline_seconds,
                                    )
                                    scenario = Scenario(driver, Providers(
                                        gamma, server, receiver, trace,
                                    ))
                                    await scenario.execute()
                                    integer = TypeAdapter(int)
                                    report = AcceptanceReport(
                                        counts=Counts(
                                            events=integer.validate_python(rows(fixture.database,
                                                "SELECT COUNT(*) FROM incoming_events")[0][0]),
                                            deliveries=integer.validate_python(rows(fixture.database,
                                                "SELECT COUNT(*) FROM deliveries")[0][0]),
                                            attempts=integer.validate_python(rows(fixture.database,
                                                "SELECT COUNT(*) FROM delivery_attempts")[0][0]),
                                            decrypted=len(scenario.decrypted),
                                            room_requests=len(trace.rooms),
                                            room_events=server.timeline_count,
                                            keyshare_requests=len(trace.shares),
                                            gamma_requests=gamma.requests,
                                            dlq_requeued=integer.validate_python(rows(
                                                fixture.database,
                                                "SELECT COUNT(*) FROM dead_letters "
                                                "WHERE state='requeued'")[0][0]),
                                        ),
                                        checks=tuple(scenario.checks),
                                        origins=tuple(driver.origins),
                                        daemons=tuple(driver.daemons),
                                        operator_exit_codes=tuple(driver.command_exits),
                                        body_sha256=tuple(scenario.decrypted),
                                        snapshot_sha256=fixture.snapshot.config_hash,
                                        checkpoint_revisions=(1, 2, 3, 4),
                                        elapsed_seconds=monotonic() - started,
                                    )
                                    assert receiver.room_key_count >= 5, "actual_olm_key_sharing"
                                    return report
    finally:
        os.umask(previous_umask)


class _Arguments(argparse.Namespace):
    relay_path: Path
    deadline_seconds: float


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bounded synthetic Polymarket to native Matrix QA.",
    )
    parser.add_argument("--relay-path", type=Path, required=True)
    parser.add_argument("--deadline-seconds", type=float, default=90)
    arguments = parser.parse_args(namespace=_Arguments())
    try:
        report = asyncio.run(run_acceptance(AcceptanceOptions(
            relay_path=arguments.relay_path.resolve(), deadline_seconds=arguments.deadline_seconds,
        )))
    except AcceptanceError as error:
        code = error.code
    except AcceptanceFailure:
        code = "artifact_origins"
    except TimeoutError:
        code = "deadline"
    except (AssertionError, KeyError, IndexError):
        code = "scenario_assertion"
    except ValidationError:
        code = "validation"
    except (OSError, sqlite3.Error):
        code = "io"
    else:
        print(report.model_dump_json())
        return 0
    print(json.dumps({"result": "FAIL", "scope": "loopback_small", "code": code}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
