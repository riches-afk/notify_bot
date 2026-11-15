import json
import sqlite3
from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    initialize_room_tofu,
    read_room_tofu,
    require_room_tofu,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture
from tests.infrastructure.test_matrix_room_fixture import RoomTofuFixture


class MatrixRoomTofuTests(RoomTofuFixture):
    def test_persists_roster_and_both_keys_when_initialized_and_reopened(self) -> None:
        """Given peers and own sibling; When initialized/reopened; Then exact trust persists."""
        initialize_room_tofu(self.store, self.baseline)
        self.state.close()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            self.assertEqual(read_room_tofu(store, self.baseline.room_id), self.baseline)
            require_room_tofu(store, self.baseline, required=True)
            for peer in (self.peer_device, self.sibling):
                self.assertTrue(store.is_device_verified(peer))
                self.assertFalse(peer.verified)
                restored = store.load_device_keys()[peer.user_id][peer.id]
                self.assertEqual(restored.keys, peer.keys)
                self.assertTrue(restored.verified)
            self.assertIsNone(store.read_pin(self.connection.user_id, self.connection.device_id))

    def test_keeps_baseline_immutable_when_fields_are_assigned(self) -> None:
        """Given a typed baseline; When reassigned; Then frozen fields reject mutation."""
        with self.assertRaises(FrozenInstanceError):
            self.baseline.__setattr__("room_id", "!different:example.org")

    def test_stores_canonical_arrays_when_input_contains_duplicates_or_reordering(self) -> None:
        """Given equivalent unordered input; When initialized; Then sorted unique JSON persists."""
        baseline = replace(self.baseline, joined_users=self.baseline.joined_users[::-1] * 2,
                           devices=self.baseline.devices[::-1] * 2)
        initialize_room_tofu(self.store, baseline)
        self.assertEqual(read_room_tofu(self.store, baseline.room_id), self.baseline)
        row = self.store.database.connection().execute(
            "SELECT joined_users_json,devices_json FROM relay_matrix_room_tofu",
        ).fetchone()
        self.assertEqual(row, (
            json.dumps(self.baseline.joined_users, separators=(",", ":")),
            json.dumps([(device.user_id, device.device_id, device.ed25519, device.curve25519)
                        for device in self.baseline.devices], separators=(",", ":")),
        ))

    def test_refuses_repeat_initialization_when_baseline_already_exists(self) -> None:
        """Given an initialized room; When initialized identically again; Then deny unchanged."""
        initialize_room_tofu(self.store, self.baseline)
        before = self.snapshot()
        with self.assertRaises(MatrixSessionError) as raised:
            initialize_room_tofu(self.store, self.baseline)
        self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(self.snapshot(), before)

    def test_rejects_changes_when_roster_devices_or_either_key_differ(self) -> None:
        """Given a baseline; When membership/device coverage/keys drift; Then fail closed."""
        initialize_room_tofu(self.store, self.baseline)
        first, second = self.baseline.devices
        variants = (
            replace(self.baseline, joined_users=self.baseline.joined_users + ("@new:example.org",)),
            replace(self.baseline, joined_users=(self.connection.user_id,)),
            replace(self.baseline, devices=(first,)),
            replace(self.baseline, devices=self.baseline.devices + (
                replace(second, device_id="NEW"),)),
            replace(self.baseline, devices=(replace(first, ed25519=second.ed25519), second)),
            replace(self.baseline, devices=(replace(first, curve25519=second.curve25519), second)),
        )
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(MatrixSessionError):
                require_room_tofu(self.store, changed)

    def test_leaves_manual_room_untouched_when_v2_has_global_pins_but_no_room_row(self) -> None:
        """Given global manual trust only; When optional room checked; Then never infer a roster."""
        self.store.pin_device(self.peer_device)
        before = self.snapshot()
        self.assertIsNone(read_room_tofu(self.store, self.baseline.room_id))
        require_room_tofu(self.store, self.baseline)
        with self.assertRaises(MatrixSessionError):
            require_room_tofu(self.store, self.baseline, required=True)
        self.assertEqual(self.snapshot(), before)

    def test_preserves_matching_trust_when_a_device_was_manually_pinned(self) -> None:
        """Given matching trusted keys; When TOFU initializes; Then existing trust stays intact."""
        self.store.pin_device(self.peer_device)
        pin = self.store.read_pin(self.peer_device.user_id, self.peer_device.id)
        initialize_room_tofu(self.store, self.baseline)
        self.assertEqual(self.store.read_pin(self.peer_device.user_id, self.peer_device.id), pin)
        self.assertTrue(self.peer_device.verified)
        self.assertTrue(self.store.is_device_verified(self.peer_device))

    def test_retains_all_devices_when_joined_user_has_multiple_devices(self) -> None:
        """Given multiple peer devices and own sibling; When initialized; Then all keys persist."""
        second = self.peer()
        second.device_id = "SECOND"
        baseline = replace(self.baseline, devices=self.baseline.devices + (self.verified(second),))
        initialize_room_tofu(self.store, baseline)
        self.assertEqual(read_room_tofu(self.store, baseline.room_id), baseline)
        self.assertTrue(self.store.is_device_verified(second))
        self.assertFalse(second.verified)

    def test_rejects_roster_removal_when_joined_user_has_no_devices(self) -> None:
        """Given a member without devices; When removed; Then unchanged devices do not authorize."""
        baseline = replace(self.baseline, joined_users=(
            *self.baseline.joined_users, "@silent:example.org",
        ))
        initialize_room_tofu(self.store, baseline)
        with self.assertRaises(MatrixSessionError):
            require_room_tofu(self.store, self.baseline)

    def test_refuses_invalid_coverage_when_baseline_initialization_is_requested(self) -> None:
        """Given invalid roster coverage; When initializing; Then no pins or room row appear."""
        own = self.verified(self.sibling)
        invalid = (
            replace(self.baseline, room_id=""),
            replace(self.baseline, devices=()),
            replace(self.baseline, joined_users=(self.peer_device.user_id,)),
            replace(self.baseline, joined_users=(self.connection.user_id,)),
            replace(self.baseline, devices=(replace(own, device_id=self.connection.device_id),)),
            replace(self.baseline, devices=(replace(own, ed25519=""),)),
            replace(self.baseline, devices=(own, replace(own, curve25519="different"))),
        )
        before = self.snapshot()
        for baseline in invalid:
            with self.subTest(baseline=baseline), self.assertRaises(MatrixSessionError):
                initialize_room_tofu(self.store, baseline)
            self.assertEqual(self.snapshot(), before)

    def test_rejects_sql_mutations_when_baseline_is_already_stored(self) -> None:
        """Given immutable room state; When UPDATE/DELETE/duplicate INSERT runs; Then abort."""
        initialize_room_tofu(self.store, self.baseline)
        for sql in (
            "UPDATE relay_matrix_room_tofu SET version=1",
            "DELETE FROM relay_matrix_room_tofu",
            *(f"{verb} INTO relay_matrix_room_tofu SELECT * FROM relay_matrix_room_tofu{suffix}"
              for verb in ("INSERT", "INSERT OR REPLACE", "INSERT OR IGNORE")
              for suffix in ("", " WHERE 1 ON CONFLICT(room_id) DO UPDATE SET version=1")),
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.store.database.connection().execute(sql)


class MatrixRoomLegacyTests(MatrixFixture):
    def test_preserves_manual_v1_when_optional_room_baseline_is_absent(self) -> None:
        """Given legacy manual trust; When room APIs read/check; Then no migration or writes."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            baseline = RoomTofuBaseline("!room:example.org", (
                self.connection.user_id, peer.user_id,
            ), (RoomTofuFixture.verified(peer),))
            before = tuple(store.database.connection().iterdump())
            self.assertIsNone(read_room_tofu(store, baseline.room_id))
            require_room_tofu(store, baseline)
            operations: tuple[Callable[[], None], ...] = (
                lambda: require_room_tofu(store, baseline, required=True),
                lambda: initialize_room_tofu(store, baseline),
            )
            for operation in operations:
                with self.assertRaises(MatrixSessionError):
                    operation()
            self.assertEqual(tuple(store.database.connection().iterdump()), before)
