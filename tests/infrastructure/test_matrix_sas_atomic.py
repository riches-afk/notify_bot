import sqlite3
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import StoreIntegrityError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice, SqliteStore
from tests.infrastructure.matrix_device_fixture import SignedDevice
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasAtomicTests(SasExchangeFixture):
    async def test_rolls_back_when_sqlite_rejects_sdk_trust_after_pin_insert(self) -> None:
        """Given failing trust storage; When final MAC arrives; Then keys/pin/trust roll back."""
        await self.exchange()
        await self.confirm()
        database = self.store.database.connection()
        database.execute("CREATE TRIGGER reject_trust BEFORE INSERT ON devicetruststate "
                         "BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        mac = self.remote_mac()

        with self.assertRaises(StoreIntegrityError):
            await self.receive(mac)

        self.assert_untrusted()
        self.assertEqual(database.execute("SELECT count(*) FROM devicekeys").fetchone(), (0,))
        self.assertFalse(database.in_transaction)
        database.execute("DROP TRIGGER reject_trust")
        with self.assertRaises(MatrixSessionError):
            await self.receive(mac)
        self.state.close()
        with open_matrix_state(self.connection, self.path) as reopened:
            store = reopened.attach_store()
            self.assertIsNone(store.read_pin(self.peer.user_id, self.peer.id))
            self.assertFalse(store.is_device_verified(self.peer))
            self.assertEqual(store.load_device_keys()[self.peer.user_id], {})

    async def test_rolls_back_when_pin_insert_fails_after_sdk_keys(self) -> None:
        """Given failing pin storage; When peer confirms; Then no SDK key row or pin survives."""
        await self.exchange()
        await self.confirm()
        database = self.store.database.connection()
        database.execute("CREATE TRIGGER reject_pin BEFORE INSERT ON relay_matrix_pins "
                         "BEGIN SELECT RAISE(ABORT, 'test failure'); END")

        with self.assertRaises(sqlite3.IntegrityError):
            await self.receive(self.remote_mac())

        self.assert_untrusted()
        self.assertEqual(database.execute("SELECT count(*) FROM devicekeys").fetchone(), (0,))
        database.execute("DROP TRIGGER reject_pin")

    async def test_restores_memory_when_error_follows_sdk_trust_mutation(self) -> None:
        """Given SDK trust mutates before a storage error; When rolling back; Then memory agrees."""
        await self.exchange()
        await self.confirm()
        original = SqliteStore.verify_device

        def fail_after_mutation(store: SqliteStore, device: OlmDevice) -> bool:
            original(store, device)
            raise sqlite3.IntegrityError("test failure after SDK mutation")

        with (
            patch.object(SqliteStore, "verify_device", fail_after_mutation),
            self.assertRaises(sqlite3.IntegrityError),
        ):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_a_completed_mac_is_replayed(self) -> None:
        """Given committed SAS trust; When the same MAC returns; Then consumed proof is refused."""
        await self.exchange()
        await self.confirm()
        mac = self.remote_mac()
        await self.receive(mac)

        with self.assertRaises(MatrixSessionError):
            await self.receive(mac)

        self.assert_reopened()

    async def test_rolls_back_when_local_confirmation_finishes_after_peer_mac(self) -> None:
        """Given peer MAC and failing pin storage; When local confirms; Then rollback on reopen."""
        await self.exchange()
        await self.receive(self.remote_mac())
        database = self.store.database.connection()
        database.execute("CREATE TRIGGER reject_pin BEFORE INSERT ON relay_matrix_pins "
                         "BEGIN SELECT RAISE(ABORT, 'test failure'); END")

        with self.assertRaises(sqlite3.IntegrityError):
            await self.confirm()

        self.assert_untrusted()
        database.execute("DROP TRIGGER reject_pin")
        with self.assertRaises(MatrixSessionError):
            await self.confirm()
        self.state.close()
        with open_matrix_state(self.connection, self.path) as reopened:
            store = reopened.attach_store()
            self.assertIsNone(store.read_pin(self.peer.user_id, self.peer.id))
            self.assertFalse(store.is_device_verified(self.peer))

    async def test_rejects_when_sas_keys_conflict_with_an_active_pin(self) -> None:
        """Given an active pin for other keys; When new SAS completes; Then never rotate it."""
        signed = SignedDevice()
        old = OlmDevice(self.peer.user_id, self.peer.id, {
            "ed25519": signed.account.ed25519_key.to_base64(),
            "curve25519": signed.account.curve25519_key.to_base64(),
        })
        self.store.pin_device(old)
        pin = self.store.read_pin(old.user_id, old.id)
        await self.exchange()
        await self.confirm()

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assertEqual(self.store.read_pin(old.user_id, old.id), pin)
        self.assertTrue(self.store.is_device_verified(old))
        self.assertFalse(self.store.is_device_verified(self.peer))
        self.assertFalse(self.peer.verified)

    async def test_rotates_when_prior_pin_was_explicitly_revoked_before_sas(self) -> None:
        """Given revoked older keys; When fresh SAS completes; Then authorized rotation reopens."""
        signed = SignedDevice()
        old = OlmDevice(self.peer.user_id, self.peer.id, {
            "ed25519": signed.account.ed25519_key.to_base64(),
            "curve25519": signed.account.curve25519_key.to_base64(),
        })
        self.store.pin_device(old)
        self.store.revoke_pin(old)
        await self.exchange()
        await self.confirm()

        await self.receive(self.remote_mac())

        self.assert_reopened()
