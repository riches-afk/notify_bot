import json

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_room_tofu import (
    read_room_tofu,
    require_room_tofu,
)
from tests.infrastructure.test_matrix_room_fixture import RoomTofuFixture


class MatrixRoomReadTests(RoomTofuFixture):
    def test_refuses_tampered_rows_when_json_is_malformed_or_noncanonical(self) -> None:
        """Given untrusted persisted rows; When read; Then never fall back to manual trust."""
        users = json.dumps(self.baseline.joined_users, separators=(",", ":"))
        devices = [[device.user_id, device.device_id, device.ed25519, device.curve25519]
                   for device in self.baseline.devices]
        encoded = json.dumps(devices, separators=(",", ":"))
        malformed = (
            ("not-json", encoded), ("null", encoded), ("{}", encoded),
            ('[1]', encoded), ('[""]', encoded), ('[]', encoded),
            (json.dumps(self.baseline.joined_users), encoded),
            (json.dumps(self.baseline.joined_users[::-1], separators=(",", ":")), encoded),
            (json.dumps(self.baseline.joined_users * 2, separators=(",", ":")), encoded),
            (users, "not-json"), (users, "null"), (users, "{}"), (users, "[]"),
            (users, '[1]'), (users, '[["short"]]'), (users, json.dumps(devices)),
            (users, json.dumps(devices[::-1], separators=(",", ":"))),
            (users, json.dumps(devices * 2, separators=(",", ":"))),
            (users, json.dumps([[1, "DEV", "ed", "curve"]], separators=(",", ":"))),
            (users, json.dumps([[self.connection.user_id, "DEV", "", "curve"]],
                              separators=(",", ":"))),
            (users, json.dumps([[self.connection.user_id, self.connection.device_id,
                                "ed", "curve"]], separators=(",", ":"))),
            (users, json.dumps([["@outsider:example.org", "DEV", "ed", "curve"]],
                              separators=(",", ":"))),
            (json.dumps([self.peer_device.user_id], separators=(",", ":")), encoded),
            (users, json.dumps([devices[0], devices[0][:3] + ["changed"]],
                              separators=(",", ":"))),
        )
        database = self.store.database.connection()
        for index, (joined_json, devices_json) in enumerate(malformed):
            room_id = f"!tampered{index}:example.org"
            database.execute("INSERT INTO relay_matrix_room_tofu VALUES(?,1,?,?)",
                             (room_id, joined_json, devices_json))
            with self.subTest(index=index), self.assertRaises(MatrixSessionError) as raised:
                read_room_tofu(self.store, room_id)
            self.assertEqual(raised.exception.category, "permanent")

    def test_refuses_when_persisted_baseline_version_is_unsupported(self) -> None:
        """Given a row bypassing the SQL check; When read; Then reject its unsupported version."""
        database = self.store.database.connection()
        database.execute("PRAGMA ignore_check_constraints=ON")
        database.execute("INSERT INTO relay_matrix_room_tofu VALUES(?,2,'[]','[]')",
                         (self.baseline.room_id,))
        with self.assertRaises(MatrixSessionError):
            require_room_tofu(self.store, self.baseline)
