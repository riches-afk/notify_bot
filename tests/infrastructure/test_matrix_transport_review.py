import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import Api
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_transport_fixture import (
    encrypted_content,
    guarded_client,
    held_http_close,
)
from tests.manual.matrix_server import matrix_server
from tests.manual.matrix_state import ROOM_ID


class FalsyCloseFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


class MatrixQueryAdmissionTests(IsolatedAsyncioTestCase):
    async def test_denies_whoami_when_unknown_query_value_is_empty(self) -> None:
        """Given no HTTP client; When admitting an unknown blank query key; Then deny locally."""
        policy = MatrixTransportPolicy(ROOM_ID)

        with self.assertRaises(MatrixSessionError):
            policy.check("GET", "/_matrix/client/v3/account/whoami?unexpected=", None)

    async def test_denies_room_send_when_unknown_query_value_is_empty(self) -> None:
        """Given an armed native envelope; When a blank unknown key is added; Then deny locally."""
        policy = MatrixTransportPolicy(ROOM_ID)
        permit, content = encrypted_content(ROOM_ID)
        method, path, data = Api.room_send(
            "", ROOM_ID, "m.room.encrypted", content, permit.transaction_id,
        )

        with policy.attempt():
            policy.arm_room(permit)
            with self.assertRaises(MatrixSessionError):
                policy.check(method, path + "&unexpected=", data)

    async def test_allows_queries_when_only_approved_sdk_keys_have_blank_values(self) -> None:
        """Given approved SDK keys; When their values are blank; Then preserve admission."""
        policy = MatrixTransportPolicy(ROOM_ID)
        paths = (
            "/_matrix/client/v3/account/whoami?access_token=",
            "/_matrix/client/v3/sync?access_token=&since=&full_state=&timeout="
            "&set_presence=&filter=",
        )

        for path in paths:
            with self.subTest(path=path):
                self.assertFalse(policy.check("GET", path, None))


class MatrixCloseCancellationTests(IsolatedAsyncioTestCase):
    async def test_preserves_first_cancellation_when_close_is_cancelled_twice(self) -> None:
        """Given held physical close; When cancelled twice; Then propagate the first arguments."""
        async with matrix_server() as server, guarded_client(server) as client:
            await client.whoami()
            session = client.client_session
            assert session is not None
            async with held_http_close() as gate:
                closing = asyncio.create_task(client.close())
                try:
                    await gate.entered.wait()
                    closing.cancel("first close cancellation")
                    await turn()
                    closing.cancel("later close cancellation")
                    await turn()
                    self.assertFalse(closing.done())
                    gate.release.set()
                    with self.assertRaises(asyncio.CancelledError) as raised:
                        await closing
                    self.assertEqual(raised.exception.args, ("first close cancellation",))
                    self.assertTrue(session.closed)
                finally:
                    gate.release.set()
                    await asyncio.gather(closing, return_exceptions=True)

    async def test_preserves_falsy_close_fault_when_cancellation_precedes_failure(self) -> None:
        """Given a falsy physical close fault; When cancelled twice; Then that same fault wins."""
        async with matrix_server() as server:
            client = guarded_client(server)
            await client.whoami()
            session = client.client_session
            assert session is not None
            failure = FalsyCloseFault("synthetic physical close failure")
            async with held_http_close(failure=failure) as gate:
                closing = asyncio.create_task(client.close())
                try:
                    await gate.entered.wait()
                    closing.cancel("first close cancellation")
                    await turn()
                    closing.cancel("later close cancellation")
                    await turn()
                    self.assertFalse(closing.done())
                    gate.release.set()
                    with self.assertRaises(FalsyCloseFault) as raised:
                        await closing
                    self.assertIs(raised.exception, failure)
                    self.assertTrue(session.closed)
                finally:
                    gate.release.set()
                    await asyncio.gather(closing, return_exceptions=True)
