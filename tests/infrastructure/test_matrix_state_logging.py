import asyncio
import logging
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture


class MatrixStateLoggingTests(MatrixFixture, IsolatedAsyncioTestCase):
    async def test_keeps_unrelated_logs_when_state_handle_is_idle(self) -> None:
        """Given idle owned state; When another task logs Peewee; Then its logs stay visible."""
        async def unrelated() -> None:
            logging.getLogger("peewee").warning("unrelated-task-visible")

        with (
            self.assertLogs(level="DEBUG") as captured,
            create_matrix_state(self.connection, self.path),
        ):
            await asyncio.create_task(unrelated())
            logging.getLogger("application.matrix").info("application-visible")
        self.assertEqual(captured.output, [
            "WARNING:peewee:unrelated-task-visible",
            "INFO:application.matrix:application-visible",
        ])

    async def test_preserves_user_logger_configuration_when_state_is_idle_or_closed(self) -> None:
        """Given user logging configuration; When holding state; Then install no lifetime filter."""
        logger = logging.getLogger("peewee")
        original = (tuple(logger.filters), tuple(logger.handlers), logger.level,
                    logger.disabled, logger.propagate)
        with create_matrix_state(self.connection, self.path):
            self.assertEqual((tuple(logger.filters), tuple(logger.handlers), logger.level,
                              logger.disabled, logger.propagate), original)
        self.assertEqual((tuple(logger.filters), tuple(logger.handlers), logger.level,
                          logger.disabled, logger.propagate), original)

    async def test_hides_owned_sql_material_when_creating_using_and_reopening_state(self) -> None:
        """Given DEBUG handlers; When owned operations use real crypto/SQL; Then emit no SQL."""
        with self.assertLogs(level="DEBUG") as captured:
            with create_matrix_state(self.connection, self.path) as state:
                store = state.attach_store()
                account = store.load_account()
                store.save_account(account)
                peer = self.peer()
                store.pin_device(peer)
                store.is_device_verified(peer)
                store.revoke_pin(peer)
                store.pin_device(self.peer())
            with open_matrix_state(self.connection, self.path) as state:
                store = state.attach_store()
                store.load_account()
                with matrix_logging_scope():
                    store.unverify_device(peer)
            logging.getLogger("application.matrix").info("finished-visible")
        self.assertEqual(captured.output, ["INFO:application.matrix:finished-visible"])
