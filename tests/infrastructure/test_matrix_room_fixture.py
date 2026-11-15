from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice
from tests.infrastructure.matrix_fixture import MatrixFixture


class RoomTofuFixture(MatrixFixture):
    def setUp(self) -> None:
        super().setUp()
        self.provision()
        self.state = open_matrix_state(self.connection, self.path)
        self.addCleanup(self.state.close)
        self.store = self.state.attach_store()
        migrate_room_tofu(self.store)
        self.peer_device = self.peer()
        self.sibling = OlmDevice(self.connection.user_id, "SIBLING", OlmAccount().identity_keys)
        self.baseline = RoomTofuBaseline(
            "!room:example.org", (self.connection.user_id, self.peer_device.user_id),
            (self.verified(self.sibling), self.verified(self.peer_device)),
        )

    @staticmethod
    def verified(device: OlmDevice) -> VerifiedMatrixDevice:
        return VerifiedMatrixDevice(
            device.user_id, device.id, device.ed25519, device.curve25519,
        )

    def snapshot(self) -> tuple[str, ...]:
        return tuple(self.store.database.connection().iterdump())
