import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.operations import StatusReport
from tests.manual.cli_process import ChildLimits, PythonChild, python_child
from tests.manual.loopback_config import LoopbackConfiguration
from tests.manual.phase7_acceptance_models import AcceptanceFailure, Reconciliation
from tests.manual.phase7_acceptance_reconcile import durable_counts, reconcile

_STATUS: Final = TypeAdapter(StatusReport)


async def cli_status(
    config: LoopbackConfiguration, environment: Mapping[str, str], *, cold: bool = False,
) -> StatusReport:
    command = "health" if cold else "status"
    async with python_child(
        ("-m", "relay_engine", command, "-c", str(config.path)),
        cwd=config.path.parent, environment=environment,
        limits=ChildLimits(deadline_seconds=10, tail_bytes=65536),
    ) as probe:
        async with asyncio.timeout(10):
            code = await probe.wait()
        if (code != int(cold) or probe.deadline_expired or probe.forced_kill
                or probe.stdout_path.stat().st_size > 65536 or probe.tail().stderr):
            raise AcceptanceFailure("cold_health" if cold else "source_status")
        return _STATUS.validate_json(probe.tail().stdout)


async def _next_observation(child: PythonChild, deadline: float) -> None:
    child.ensure_running()
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise AcceptanceFailure("deadline")
    try:
        async with asyncio.timeout(min(0.05, remaining)):
            await child.wait()
    except TimeoutError:
        return
    raise AcceptanceFailure("child_exit")


@dataclass(frozen=True, slots=True)
class StageVerifier:
    config: LoopbackConfiguration
    environment: Mapping[str, str]

    async def wait(
        self, child: PythonChild, per_source: int,
    ) -> tuple[Reconciliation, StatusReport]:
        deadline = child.started + child.limits.deadline_seconds
        ledger = self.config.sinks[0].ledger
        while monotonic() < deadline:
            child.ensure_running()
            counts = await asyncio.to_thread(durable_counts, self.config.database)
            if counts is not None:
                if (counts.events > 2 * per_source or counts.deliveries > 4 * per_source
                        or counts.dlq):
                    raise AcceptanceFailure("durable_counts")
                receipts = await asyncio.to_thread(ledger.counts)
                if counts.drained(per_source) and receipts.deliveries == 4 * per_source:
                    checked = await asyncio.to_thread(
                        reconcile, self.config.database, ledger.path, per_source,
                    )
                    status = await cli_status(self.config, self.environment)
                    runtime = status.runtime
                    if (status.healthy and runtime is not None
                            and runtime.identity.pid == child.pid
                            and tuple(item.source_id for item in runtime.telemetry.sources)
                            == ("feed", "stream")
                            and all(item.last_success_at_ms is not None
                                    for item in runtime.telemetry.sources)):
                        return checked, status
            await _next_observation(child, deadline)
        raise AcceptanceFailure("deadline")


def failure_tails(child: PythonChild, failure: AcceptanceFailure) -> None:
    def redact(raw: bytes) -> str:
        text = raw.decode("utf-8", errors="replace")[-2048:]
        text = re.sub(r"(?:https?|wss?|json)://\S+", "[url]", text)
        text = re.sub(r"/[^\s\"']+", "[path]", text)
        return text.replace("synthetic-token", "[redacted]")

    output = child.tail()
    failure.stdout_tail = redact(output.stdout)
    failure.stderr_tail = redact(output.stderr)
