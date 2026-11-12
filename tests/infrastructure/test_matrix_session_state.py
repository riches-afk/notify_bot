import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from tests.infrastructure.matrix_session_fixture import message
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture


class MatrixSessionStateTests(MatrixSessionFixture):
    async def test_rejects_without_sdk_or_http_when_device_binding_differs(self) -> None:
        """Given another device's store; When sending; Then local identity cannot be replaced."""
        session = NioMatrixSession(self.options, replace(self.connection, device_id="OTHER"),
                                   ssl_context=self.server.client_ssl_context)
        try:
            with (
                patch("relay_engine.infrastructure.matrix_session.GuardedMatrixClient",
                      side_effect=AssertionError("SDK opened")),
                self.assertRaises(MatrixSessionError),
            ):
                await session.send_encrypted(message(self.server))
        finally:
            await session.aclose()
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_is_inert_when_constructed_and_closed_unused(self) -> None:
        """Given unopened handles; When constructing and closing; Then no state or SDK is opened."""
        with (
            patch("relay_engine.infrastructure.matrix_session.open_matrix_state",
                  side_effect=AssertionError("state opened")),
            patch("relay_engine.infrastructure.matrix_session.GuardedMatrixClient",
                  side_effect=AssertionError("SDK opened")),
        ):
            session = self.new_session()
            await session.aclose()
            await session.aclose()
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_rejects_without_sdk_or_http_when_state_is_missing(self) -> None:
        """Given absent local state; When sending; Then no provisioning or network can occur."""
        path = self.root / "absent"
        session = NioMatrixSession(self.options.model_copy(update={
            "crypto_store_path": str(path),
        }), self.connection, ssl_context=self.server.client_ssl_context)
        try:
            with (
                patch("relay_engine.infrastructure.matrix_session.GuardedMatrixClient",
                      side_effect=AssertionError("SDK opened")),
                self.assertRaises(MatrixSessionError),
            ):
                await session.send_encrypted(message(self.server))
        finally:
            await session.aclose()
        self.assertFalse(path.exists())
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_rejects_without_http_when_pickle_key_is_wrong(self) -> None:
        """Given a wrong pickle secret; When sending; Then no replacement identity is generated."""
        session = NioMatrixSession(self.options, replace(self.connection, pickle_key="x" * 32),
                                   ssl_context=self.server.client_ssl_context)
        try:
            with self.assertRaises(MatrixSessionError):
                await session.send_encrypted(message(self.server))
        finally:
            await session.aclose()
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_rejects_without_sdk_or_http_when_account_pickle_is_corrupt(self) -> None:
        """Given damaged native state; When sending; Then the SDK cannot regenerate an account."""
        with closing(sqlite3.connect(self.path / "crypto.db")) as database, database:
            database.execute("UPDATE accounts SET account=?", (b"corrupt native pickle",))
        with patch("relay_engine.infrastructure.matrix_session.GuardedMatrixClient",
                   side_effect=AssertionError("SDK opened")):
            await self.assert_blocked()
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_rejects_without_http_when_another_owner_holds_state(self) -> None:
        """Given exclusive ownership; When another session sends; Then no network is admitted."""
        with open_matrix_state(self.connection, self.path):
            await self.assert_blocked()
        self.assertEqual(self.server.request_count, self.baseline)

    async def test_preserves_original_fault_when_store_restore_fails(self) -> None:
        """Given an unexpected storage fault; When restoring; Then preserve its exact identity."""
        failure = sqlite3.OperationalError("private raw storage failure")
        with (
            patch.object(GuardedMatrixStore, "load_account", side_effect=failure),
            self.assertRaises(sqlite3.OperationalError) as raised,
        ):
            await self.send()
        self.assertIs(raised.exception, failure)
        self.assertEqual(self.server.request_count, self.baseline)
        with open_matrix_state(self.connection, self.path):
            pass

    async def test_prevents_key_egress_when_account_save_fails(self) -> None:
        """Given an upload-boundary save fault; When sending; Then no account keys leave disk."""
        failure = sqlite3.OperationalError("private account save failure")
        with (
            patch.object(GuardedMatrixStore, "save_account", side_effect=failure),
            self.assertRaises(sqlite3.OperationalError) as raised,
        ):
            await self.send()
        self.assertIs(raised.exception, failure)
        kinds = [record.kind for record in self.server.records]
        self.assertNotIn("upload", kinds)
        self.assertNotIn("to_device", kinds)
        self.assertNotIn("room_send", kinds)
