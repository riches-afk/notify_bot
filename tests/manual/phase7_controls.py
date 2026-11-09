# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
# How to run with already provisioned project dependencies (no resolution/install):
# PYTHONPATH=.:src timeout --signal=TERM --kill-after=15s 180s \
#   python3 -m tests.manual.phase7_controls
# Wheel-first: set PHASE7_RELAY_PATH and PYTHONPATH=.:<selected-extracted-wheel-root>.
"""Bounded loopback CLI controls, not workload acceptance or production approval.

Recovery intentionally SIGKILLs one owned PID and expires only persisted send leases.
The online backup has a distinct SQLite file identity; both copies retain domain IDs.
WSS stable-ID replay belongs to this fixture, not generic ws_json resume semantics.
"""

import argparse
import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Literal, assert_never

from tests.manual.phase7_control_dlq import dlq_privacy_control
from tests.manual.phase7_control_io import ControlReport
from tests.manual.phase7_control_recovery import crash_backup_control
from tests.manual.phase7_control_shutdown import repeated_signals_control

type Scenario = Literal["all", "dlq", "recovery", "shutdown"]


class ControlArguments(argparse.Namespace):
    scenario: Scenario
    relay_path: Path


async def run_controls(arguments: ControlArguments) -> None:
    controls: tuple[Callable[[Path], Awaitable[ControlReport]], ...]
    match arguments.scenario:
        case "all":
            controls = (dlq_privacy_control, crash_backup_control, repeated_signals_control)
        case "dlq":
            controls = (dlq_privacy_control,)
        case "recovery":
            controls = (crash_backup_control,)
        case "shutdown":
            controls = (repeated_signals_control,)
        case unreachable:
            assert_never(unreachable)
    for control in controls:
        report = await control(arguments.relay_path.resolve())
        print(json.dumps(asdict(report), sort_keys=True), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("all", "dlq", "recovery", "shutdown"), default="all")
    root = Path(__file__).resolve().parents[2]
    parser.add_argument(
        "--relay-path", type=Path,
        default=Path(os.environ.get("PHASE7_RELAY_PATH", str(root / "src"))),
    )
    arguments = ControlArguments()
    parser.parse_args(namespace=arguments)
    asyncio.run(run_controls(arguments))


if __name__ == "__main__":
    main()
