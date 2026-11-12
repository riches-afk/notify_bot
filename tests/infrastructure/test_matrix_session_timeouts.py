from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from tests.infrastructure.matrix_session_fixture import message
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture
from tests.manual.matrix_state import MatrixFault


class MatrixSessionTimeoutTests(MatrixSessionFixture):
    async def test_bounds_full_sync_when_sdk_requests_unlimited_http_timeout(self) -> None:
        """Given held full-state sync; When the attempt expires; Then fail before room entry."""
        fault = MatrixFault(hold=True)
        self.server.faults["sync"] = fault
        session = NioMatrixSession(self.options.model_copy(update={"timeout_seconds": 1}),
                                   self.connection, ssl_context=self.server.client_ssl_context)
        try:
            with self.assertRaises(MatrixSessionError) as raised:
                await session.send_encrypted(message(self.server))
            self.assertTrue(fault.entered.is_set())
            self.assertEqual(raised.exception.category, "transient")
            self.assertEqual(self.server.timeline_count, 0)
        finally:
            fault.release.set()
            await session.aclose()

    async def test_returns_unknown_when_attempt_expires_after_room_entry(self) -> None:
        """Given a held room request; When the attempt expires; Then acceptance remains unknown."""
        fault = MatrixFault(hold=True)
        self.server.faults["room_send"] = fault
        session = NioMatrixSession(self.options.model_copy(update={"timeout_seconds": 1}),
                                   self.connection, ssl_context=self.server.client_ssl_context)
        try:
            with self.assertRaises(MatrixSessionError) as raised:
                await session.send_encrypted(message(self.server))
            self.assertTrue(fault.entered.is_set())
            self.assertEqual(raised.exception.category, "unknown")
            self.assertEqual(len([r for r in self.server.records if r.kind == "room_send"]), 1)
        finally:
            fault.release.set()
            await session.aclose()
