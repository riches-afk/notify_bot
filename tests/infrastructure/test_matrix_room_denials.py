import sqlite3
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_room_tofu import (
    initialize_room_tofu,
    read_room_tofu,
)
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.test_matrix_room_fixture import RoomTofuFixture


class MatrixRoomDenialTests(RoomTofuFixture):
    def test_denies_without_revival_when_existing_pin_or_sdk_state_conflicts(self) -> None:
        """Given durable denial or key drift; When TOFU initializes; Then all state is unchanged."""
        for denial in ("revoked", "pin_ed25519", "pin_curve25519", "sdk_ed25519",
                       "sdk_curve25519", "deleted", "ignored", "blacklisted"):
            with self.subTest(denial=denial):
                device = self.peer()
                device.device_id = denial
                fresh = self.verified(device)
                self.store.save_device_keys({device.user_id: {device.id: device}})
                if denial.startswith("pin_") or denial == "revoked":
                    self.store.pin_device(device)
                if denial == "revoked":
                    self.store.revoke_pin(device)
                elif denial == "deleted":
                    device.deleted = True
                    self.store.save_device_keys({device.user_id: {device.id: device}})
                elif denial == "ignored":
                    self.store.ignore_device(device)
                elif denial == "blacklisted":
                    self.store.blacklist_device(device)
                elif denial.startswith("pin_"):
                    fresh = replace(fresh, **{denial[4:]: self.peer().keys[denial[4:]]})
                elif denial.startswith("sdk_"):
                    device.keys[denial[4:]] = self.peer().keys[denial[4:]]
                    self.store.save_device_keys({device.user_id: {device.id: device}})
                baseline = replace(self.baseline, devices=(self.verified(self.sibling), fresh))
                before = self.snapshot()
                trust = device.trust_state
                with self.assertRaises(MatrixSessionError) as raised:
                    initialize_room_tofu(self.store, baseline)
                self.assertEqual(raised.exception.category, "permanent")
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(device.trust_state, trust)

    def test_rolls_back_all_devices_when_second_pin_fails_after_verification(self) -> None:
        """Given two recipients; When second pin faults; Then keys, pins and trust roll back."""
        original = self.store.pin_device
        calls: list[str] = []

        def fail_second(device: OlmDevice) -> None:
            original(device)
            calls.append(device.id)
            if len(calls) == 2:
                raise sqlite3.OperationalError("test second pin failure")

        before = self.snapshot()
        with (
            patch.object(self.store, "pin_device", side_effect=fail_second),
            self.assertRaises(sqlite3.OperationalError),
        ):
            initialize_room_tofu(self.store, self.baseline)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.peer_device.verified)
        self.assertFalse(self.sibling.verified)
        self.assertIsNone(read_room_tofu(self.store, self.baseline.room_id))

    def test_rolls_back_all_pins_when_baseline_insert_is_denied(self) -> None:
        """Given verified detached recipients; When room INSERT fails; Then no trust commits."""
        database = self.store.database.connection()
        verified_at_insert: list[bool] = []

        def authorize(
            action: int, table: str | None, column: str | None,
            schema: str | None, trigger: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_INSERT and table == "relay_matrix_room_tofu":
                verified_at_insert.append(all(self.store.is_device_verified(device)
                                              for device in (self.sibling, self.peer_device)))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        before = self.snapshot()
        database.set_authorizer(authorize)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                initialize_room_tofu(self.store, self.baseline)
        finally:
            database.set_authorizer(None)
        self.assertEqual(verified_at_insert, [True])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.peer_device.verified)
        self.assertFalse(self.sibling.verified)
