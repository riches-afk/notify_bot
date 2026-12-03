import asyncio
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from relay_engine.domain.models import JsonValue
from tests.manual.cli_process import ChildLimits, PythonChild, python_child, relay_command
from tests.manual.phase7_acceptance_models import OriginReceipt
from tests.manual.phase7_acceptance_origins import read_origin_receipts
from tests.manual.phase7_control_io import JSON_RECORD, scan_private_output
from tests.manual.polymarket_matrix_fixture import PipelineFixture


@dataclass(slots=True)
class AcceptanceError(Exception):
    code: str

    def __str__(self) -> str:
        return self.code


class DaemonExit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    exit_code: int
    signals_sent: int
    forced_kill: bool
    deadline_expired: bool
    unexpected_exit: bool


class Origins(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    created: OriginReceipt
    final: OriginReceipt


class CliDriver:
    def __init__(self, fixture: PipelineFixture, relay_path: Path, deadline: float) -> None:
        self.fixture = fixture
        self.relay_path = relay_path
        self.limits = ChildLimits(deadline_seconds=deadline, shutdown_seconds=5)
        self.daemons: list[DaemonExit] = []
        self.origins: list[Origins] = []
        self.command_exits: list[int] = []

    async def invoke(self, arguments: tuple[str, ...]) -> dict[str, JsonValue]:
        async with python_child(
            ("-m", "relay_engine", *arguments), cwd=self.fixture.root,
            environment=self.fixture.environment,
            limits=ChildLimits(deadline_seconds=10, shutdown_seconds=3),
        ) as child:
            code = await child.wait()
            scan_private_output(child, self.fixture.canaries)
            if code != 0 or child.forced_kill or child.deadline_expired or child.signals_sent:
                raise AcceptanceError("operator_exit")
            if child.stdout_path.stat().st_size > 65536:
                raise AcceptanceError("operator_output_limit")
            result = JSON_RECORD.validate_json(child.stdout_path.read_bytes())
            self.command_exits.append(code)
            return result

    async def matrix(self, command: str, *arguments: str) -> dict[str, JsonValue]:
        return await self.invoke((
            "matrix", command, "-c", str(self.fixture.config),
            "--client-id", self.fixture.ready.client_id, *arguments,
        ))

    async def trust(self, device_id: str, keys: dict[str, str]) -> None:
        result = await self.matrix(
            "trust", "--target-id", "room", "--user-id", "@receiver:fixture.invalid",
            "--device-id", device_id, "--ed25519", keys["ed25519"],
            "--curve25519", keys["curve25519"],
        )
        assert (result["authorized"] is True and result["pin"] == "active"
                and result["sdk_trust"] == "verified"), "operator_trust"

    async def requeue(self, identifier: str) -> dict[str, JsonValue]:
        return await self.invoke((
            "dlq", "requeue", "-c", str(self.fixture.config), identifier,
        ))

    @asynccontextmanager
    async def daemon(self) -> AsyncIterator[PythonChild]:
        origin_path = self.fixture.root / f"origins-{len(self.daemons)}.json"
        environment = {**self.fixture.environment, "PHASE7_ORIGIN_RECEIPT": str(origin_path)}
        async with python_child(
            relay_command(self.fixture.config), cwd=self.fixture.root,
            environment=environment, limits=self.limits,
        ) as child:
            yield child
            child.ensure_running()
            child.send_signal(signal.SIGTERM)
            async with asyncio.timeout(5):
                code = await child.wait()
            scan_private_output(child, self.fixture.canaries)
            if (code != 0 or child.signals_sent != 1 or child.forced_kill
                    or child.deadline_expired or child.unexpected_exit):
                raise AcceptanceError("daemon_exit")
            created, final = read_origin_receipts(origin_path, self.relay_path, child.pid)
            self.origins.append(Origins(created=created, final=final))
            self.daemons.append(DaemonExit(
                exit_code=code, signals_sent=child.signals_sent, forced_kill=child.forced_kill,
                deadline_expired=child.deadline_expired, unexpected_exit=child.unexpected_exit,
            ))
