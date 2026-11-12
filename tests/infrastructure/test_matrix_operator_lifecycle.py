import asyncio
from contextlib import ExitStack
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_operator_resources import (
    MatrixOperatorSettings,
    operator_client,
)
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.application.matrix_operator_fixture import MatrixOperatorFixture


class FalsyOperatorFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


class MatrixOperatorLifecycleTests(MatrixOperatorFixture):
    async def test_retains_lock_when_cleanup_is_repeatedly_cancelled(self) -> None:
        """Given held physical close; When cleanup is repeatedly cancelled; Then retain the lock."""
        with create_matrix_state(self.connection, self.path):
            pass
        entered, release = asyncio.Event(), asyncio.Event()
        settings = MatrixOperatorSettings(MatrixOptions(crypto_store_path=str(self.path)),
                                          self.connection)

        async def operation() -> None:
            with matrix_logging_scope(), ExitStack() as patches:
                state = open_matrix_state(self.connection, self.path)
                async with operator_client(settings, self.server.room_id, state) as client:
                    original = client.close

                    async def close() -> None:
                        entered.set()
                        await release.wait()
                        await original()

                    patches.enter_context(patch.object(client, "close", close))

        task = asyncio.create_task(operation())
        async with asyncio.timeout(3):
            await entered.wait()
        for _ in range(2):
            task.cancel()
            delivered = asyncio.Event()
            asyncio.get_running_loop().call_soon(delivered.set)
            await delivered.wait()
            with self.assertRaises(MatrixSessionError):
                open_matrix_state(self.connection, self.path)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with open_matrix_state(self.connection, self.path) as state:
            self.assertEqual(state.identity.user_id, self.identity.user_id)

    async def test_preserves_falsy_fatal_when_sdk_body_and_cleanup_both_fail(self) -> None:
        """Given falsy fatal and cleanup fault; When unwinding; Then preserve first identity."""
        with create_matrix_state(self.connection, self.path):
            pass
        primary = FalsyOperatorFault("private-programmer-fault-canary")
        settings = MatrixOperatorSettings(MatrixOptions(crypto_store_path=str(self.path)),
                                          self.connection)
        with self.assertRaises(FalsyOperatorFault) as raised, ExitStack() as patches:
            state = open_matrix_state(self.connection, self.path)
            async with operator_client(settings, self.server.room_id, state) as client:
                original = client.close

                async def close() -> None:
                    await original()
                    raise RuntimeError("private-cleanup-fault-canary")

                patches.enter_context(patch.object(client, "close", close))
                raise primary
        self.assertIs(raised.exception, primary)
        with open_matrix_state(self.connection, self.path) as state:
            self.assertEqual(state.identity.user_id, self.identity.user_id)
