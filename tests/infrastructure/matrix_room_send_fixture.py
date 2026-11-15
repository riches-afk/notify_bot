from functools import partial
from tempfile import TemporaryDirectory
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    initialize_room_tofu,
    read_room_tofu,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_session_fixture import message
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import MatrixPeer
from tests.manual.matrix_state import MatrixIdentity


class MatrixRoomSendFixture(MatrixSessionFixture):
    async def asyncSetUp(self) -> None:
        temporary = partial(TemporaryDirectory, dir="runtime", prefix="matrix-room-send-")
        with (
            patch("tests.infrastructure.matrix_session_wire_fixture.TemporaryDirectory", temporary),
            patch("tests.sources.tls_fixture.TemporaryDirectory", temporary),
        ):
            await super().asyncSetUp()

    def room_observation(self) -> RoomTofuBaseline:
        users = tuple(sorted(user for user, membership in self.server.members.items()
                             if membership == "join"))
        devices = tuple(VerifiedMatrixDevice(
            user, device, keys.keys[f"ed25519:{device}"], keys.keys[f"curve25519:{device}"],
        ) for (user, device), keys in sorted(self.server.device_keys.items())
            if user in users and (user, device) not in self.server.hidden_devices
            and (user, device) != (self.connection.user_id, self.connection.device_id))
        return RoomTofuBaseline(self.server.room_id, users, devices)

    def freeze_room(self) -> RoomTofuBaseline:
        baseline = self.room_observation()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            migrate_room_tofu(store)
            initialize_room_tofu(store, baseline)
        return baseline

    def pin_peer(self, identity: MatrixIdentity, peer: MatrixPeer) -> None:
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().pin_device(OlmDevice(
                identity.user_id, identity.device_id, peer.identity_keys,
            ))

    async def assert_changed_room_blocked(self) -> None:
        observed = self.room_observation()
        self.assertGreater(len(observed.devices), 0)
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            frozen = read_room_tofu(store, self.server.room_id)
            self.assertIsNotNone(frozen)
            self.assertNotEqual(observed, frozen)
            for device in observed.devices:
                self.assertTrue(store.is_device_verified(OlmDevice(
                    device.user_id, device.device_id,
                    {"ed25519": device.ed25519, "curve25519": device.curve25519},
                )))
        self.server.records.clear()
        before = self.server.timeline_count
        category: str | None = None
        try:
            await self.send()
        except MatrixSessionError as error:
            category = error.category
        kinds = [record.kind for record in self.server.records]
        self.assertEqual(
            (category, kinds.count("to_device"), kinds.count("room_send"),
             self.server.timeline_count - before),
            ("permanent", 0, 0, 0),
            "Room baseline drift must fail permanently before group sharing or room send",
        )

    async def assert_native_decryption(self, peer: MatrixPeer) -> None:
        response = await peer.full_sync()
        events = response.rooms.join[self.server.room_id].timeline.events
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertTrue(isinstance(event, RoomMessageText), "Native peer did not decrypt text")
        assert isinstance(event, RoomMessageText)
        self.assertTrue(event.body == message(self.server).body, "Decrypted text differs")
        self.assertGreater(peer.room_key_count, 0)
