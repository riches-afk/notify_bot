import asyncio
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_devices import parse_device_keys
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, initialize_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.manual.cli_process import PythonChild, python_child, relay_command
from tests.manual.matrix_server import MatrixServer
from tests.manual.phase7_acceptance_origins import read_origin_receipts
from tests.manual.phase7_control_io import scan_private_output
from tests.manual.polymarket_matrix_fixture import PipelineFixture
from tests.manual.polymarket_matrix_process import CliDriver, DaemonExit, Origins


class TofuCliDriver(CliDriver):
    def __init__(self, fixture: PipelineFixture, relay_path: Path, ready: MatrixReady) -> None:
        super().__init__(fixture, relay_path, 40)
        self.credentials = fixture.root / "credentials.json"
        self.credentials.write_text(ready.model_dump_json(), encoding="utf-8")
        self.credentials.chmod(0o600)
        self.credentials.with_name(".credentials.json.onboarding.lock").touch(mode=0o600)

    @asynccontextmanager
    async def daemon(self) -> AsyncIterator[PythonChild]:
        origin_path = self.fixture.root / "origins.json"
        environment = {name: value for name, value in self.fixture.environment.items()
                       if not name.startswith("MATRIX_")}
        environment["PHASE7_ORIGIN_RECEIPT"] = str(origin_path)
        arguments = (*relay_command(self.fixture.config), "--matrix-credentials",
                     str(self.credentials))
        async with python_child(arguments, cwd=self.fixture.root, environment=environment,
                                limits=self.limits) as child:
            yield child
            child.ensure_running()
            child.send_signal(signal.SIGTERM)
            async with asyncio.timeout(5):
                code = await child.wait()
            scan_private_output(child, self.fixture.canaries)
            assert (code, child.signals_sent, child.forced_kill, child.deadline_expired,
                    child.unexpected_exit) == (0, 1, False, False, False), "daemon_exit"
            created, final = read_origin_receipts(origin_path, self.relay_path, child.pid)
            self.origins.append(Origins(created=created, final=final))
            self.daemons.append(DaemonExit(
                exit_code=code, signals_sent=child.signals_sent, forced_kill=child.forced_kill,
                deadline_expired=child.deadline_expired, unexpected_exit=child.unexpected_exit,
            ))


def ready_credentials(fixture: PipelineFixture) -> MatrixReady:
    environment = fixture.environment
    return MatrixReady(
        schema_version=2, client_id="matrix", target_id="room",
        homeserver=environment["MATRIX_HOMESERVER"], user_id=environment["MATRIX_USER_ID"],
        device_id=environment["MATRIX_DEVICE_ID"], access_token=environment["MATRIX_ACCESS_TOKEN"],
        pickle_key=environment["MATRIX_PICKLE_KEY"], room_id=environment["MATRIX_ROOM"],
        crypto_store_path=str(fixture.root / "crypto"),
    )


def initialize_baseline(server: MatrixServer, ready: MatrixReady) -> None:
    users = tuple(sorted(user for user, member in server.members.items() if member == "join"))
    devices = parse_device_keys({"device_keys": {
        user: {device: keys.model_dump(mode="json")
               for (owner, device), keys in server.device_keys.items() if owner == user}
        for user in users
    }, "failures": {}}, users, allow_empty_users=True)
    recipients = tuple(device for device in devices if (device.user_id, device.device_id) != (
        ready.user_id, ready.device_id,
    ))
    with open_matrix_state(ready.connection(), Path(ready.crypto_store_path)) as state:
        store = state.attach_store()
        migrate_room_tofu(store)
        initialize_room_tofu(store, RoomTofuBaseline(ready.room_id, users, recipients))


def pin_outsider(ready: MatrixReady, device: VerifiedMatrixDevice) -> None:
    with open_matrix_state(ready.connection(), Path(ready.crypto_store_path)) as state:
        state.attach_store().pin_device(OlmDevice(device.user_id, device.device_id, {
            "ed25519": device.ed25519, "curve25519": device.curve25519,
        }))
