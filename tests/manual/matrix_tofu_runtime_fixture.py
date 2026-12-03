from pathlib import Path

from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_devices import parse_device_keys
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, initialize_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.manual.matrix_managed_fixture import write_fixture_ready
from tests.manual.matrix_server import MatrixServer
from tests.manual.polymarket_matrix_fixture import PipelineFixture
from tests.manual.polymarket_matrix_process import CliDriver


class TofuCliDriver(CliDriver):
    def __init__(self, fixture: PipelineFixture, relay_path: Path, ready: MatrixReady) -> None:
        super().__init__(fixture, relay_path, 40)
        self.credentials = write_fixture_ready(fixture.layout, ready)


def ready_credentials(fixture: PipelineFixture) -> MatrixReady:
    return MatrixReady.model_validate({**fixture.ready.model_dump(), "schema_version": 2})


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
