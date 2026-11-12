import asyncio
import logging
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.infrastructure.test_matrix_transport_review import FalsyCloseFault
from tests.manual.matrix_state import MatrixFault, MatrixIdentity


class MatrixSessionLifecycleTests(MatrixSessionFixture):
    async def test_hides_raw_sdk_error_when_success_status_contains_an_error_body(self) -> None:
        """Given a secret-bearing SDK error; When rejected; Then logs retain only app output."""
        private = "private-raw-sdk-error-value"

        async def send(request: web.Request, identity: MatrixIdentity) -> web.Response:
            return web.json_response({"errcode": "M_UNKNOWN", "error": private})

        with (
            patch.object(self.server.events, "room_send", send),
            self.assertLogs(level="DEBUG") as captured,
        ):
            with self.assertRaises(MatrixSessionError):
                await self.send()
            logging.getLogger("relay_engine.test").debug("app-error-visible")
        output = "\n".join(captured.output)
        self.assertIn("app-error-visible", output)
        self.assertNotIn(private, output)
        self.assertNotIn(self.connection.homeserver, output)
        self.assertNotIn(self.connection.access_token, output)
        self.assertNotIn(self.connection.pickle_key, output)

    async def test_drains_when_closer_is_cancelled_repeatedly(self) -> None:
        """Given held physical close; When cancelling the closer twice; Then retain first cancel."""
        async with held_http_close() as gate:
            sending = asyncio.create_task(self.send())
            closing: asyncio.Task[None] | None = None
            try:
                await gate.entered.wait()
                closing = asyncio.create_task(self.session.aclose())
                await turn()
                closing.cancel("first close")
                await turn()
                closing.cancel("later close")
                await turn()
                self.assertFalse(closing.done())
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                gate.release.set()
                await sending
                with self.assertRaises(asyncio.CancelledError) as raised:
                    await closing
                self.assertEqual(raised.exception.args, ("first close",))
            finally:
                gate.release.set()
                await asyncio.gather(sending, return_exceptions=True)
                if closing is not None:
                    await asyncio.gather(closing, return_exceptions=True)

    async def test_retries_physical_cleanup_when_store_close_failed_during_send(self) -> None:
        """Given failed SQL close; When closing later; Then release retained ownership."""
        failure = RuntimeError("physical SQL close failure")
        with (
            patch.object(GuardedMatrixStore, "close", side_effect=failure),
            self.assertRaises(RuntimeError) as raised,
        ):
            await self.send()
        self.assertIs(raised.exception, failure)
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)
        await self.session.aclose()
        with open_matrix_state(self.connection, self.path):
            pass

    async def test_keeps_sql_ownership_when_http_close_fails_before_physical_drain(self) -> None:
        """Given unfinished HTTP cleanup; When close fails; Then keep SQL locked until retry."""
        failure = RuntimeError("physical HTTP close failure")
        clients: list[GuardedMatrixClient] = []

        async def close(client: GuardedMatrixClient) -> None:
            clients.append(client)
            raise failure

        try:
            with (
                patch.object(GuardedMatrixClient, "close", close),
                self.assertRaises(RuntimeError) as raised,
            ):
                await self.send()
            self.assertIs(raised.exception, failure)
            with self.assertRaises(MatrixSessionError):
                open_matrix_state(self.connection, self.path)
            await self.session.aclose()
        finally:
            for client in clients:
                await client.close()

    async def test_close_succeeds_when_active_sender_is_cancelled(self) -> None:
        """Given close and send cancellation; When draining; Then close releases cleanly."""
        fault = MatrixFault(hold=True)
        self.server.faults["query"] = fault
        sending = asyncio.create_task(self.send())
        closing: asyncio.Task[None] | None = None
        try:
            await fault.entered.wait()
            closing = asyncio.create_task(self.session.aclose())
            await turn()
            sending.cancel("shutdown")
            with self.assertRaises(asyncio.CancelledError):
                await sending
            await closing
        finally:
            fault.release.set()
            await asyncio.gather(sending, return_exceptions=True)
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)

    async def test_holds_state_when_send_cancellation_intersects_physical_close(self) -> None:
        """Given held HTTP close; When cancelled repeatedly; Then ownership lasts through drain."""
        fault = MatrixFault(hold=True)
        self.server.faults["query"] = fault
        async with held_http_close() as gate:
            sending = asyncio.create_task(self.send())
            try:
                await fault.entered.wait()
                sending.cancel("first")
                await gate.entered.wait()
                sending.cancel("second")
                await turn()
                self.assertFalse(sending.done())
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError) as raised:
                    await sending
                self.assertEqual(raised.exception.args, ("first",))
                with open_matrix_state(self.connection, self.path):
                    pass
            finally:
                fault.release.set()
                gate.release.set()
                await asyncio.gather(sending, return_exceptions=True)

    async def test_stops_admission_when_close_waits_for_active_send(self) -> None:
        """Given an active send; When close starts; Then new sends fail while the first drains."""
        fault = MatrixFault(hold=True)
        self.server.faults["whoami"] = fault
        sending = asyncio.create_task(self.send())
        closing: asyncio.Task[None] | None = None
        try:
            await fault.entered.wait()
            closing = asyncio.create_task(self.session.aclose())
            await turn()
            with self.assertRaises(ValueConstraintError):
                await self.send("overlap")
            self.assertFalse(closing.done())
            fault.release.set()
            await sending
            await closing
            with self.assertRaises(ValueConstraintError):
                await self.send("restart")
        finally:
            fault.release.set()
            await asyncio.gather(sending, return_exceptions=True)
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)

    async def test_rejects_overlap_when_an_attempt_is_active(self) -> None:
        """Given an active attempt; When another send enters; Then do not queue overlapping work."""
        fault = MatrixFault(hold=True)
        self.server.faults["whoami"] = fault
        sending = asyncio.create_task(self.send())
        try:
            await fault.entered.wait()
            with self.assertRaises(ValueConstraintError):
                await self.send("overlap")
        finally:
            fault.release.set()
            await sending

    async def test_preserves_first_owned_fault_when_cleanup_also_fails(self) -> None:
        """Given a falsy fatal and later close fault; When sending; Then first identity wins."""
        first = FalsyCloseFault("private first owned fault")
        later = RuntimeError("private cleanup fault")
        async with held_http_close(failure=later) as gate:
            gate.release.set()
            with (
                patch.object(GuardedMatrixStore, "save_account", side_effect=first),
                self.assertRaises(FalsyCloseFault) as raised,
            ):
                await self.send()
            self.assertIs(raised.exception, first)

    async def test_hides_sdk_secrets_when_debug_logging_is_enabled(self) -> None:
        """Given DEBUG capture; When crypto sends; Then app logs survive without SDK data."""
        with self.assertLogs(level="DEBUG") as captured:
            await self.send()
            logging.getLogger("relay_engine.test").debug("application-visible")
        output = "\n".join(captured.output)
        self.assertIn("application-visible", output)
        for private in (self.connection.access_token, self.connection.pickle_key,
                        self.connection.homeserver, "private exact receiver payload"):
            self.assertNotIn(private, output)
