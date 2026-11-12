import asyncio
import logging
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.matrix_logging import matrix_logging_scope


class MatrixLoggingTests(IsolatedAsyncioTestCase):
    async def test_suppresses_sdk_when_full_operation_scope_is_active(self) -> None:
        """Given debug handlers; When crypto/DB/HTTP emit inside scope; Then hide secrets only."""
        names = ("nio.crypto.log", "nio.store.log", "nio.client.async_client", "nio.responses",
                 "peewee", "aiohttp.client", "aiohttp.internal", "aiohttp.websocket")
        with self.assertLogs(level="DEBUG") as captured:
            with matrix_logging_scope():
                for name in names:
                    logging.getLogger(name).error("private-token-url-payload")
                logging.getLogger("application.matrix").info("application-visible")
            for name in names:
                logging.getLogger(name).warning("restored-%s", name)
        output = "\n".join(captured.output)
        self.assertNotIn("private-token-url-payload", output)
        self.assertIn("application-visible", output)
        for name in names:
            self.assertIn("restored-" + name, output)

    async def test_preserves_other_tasks_when_one_task_owns_scope(self) -> None:
        """Given another SDK user; When tasks overlap; Then only owned operation is suppressed."""
        entered, release = asyncio.Event(), asyncio.Event()
        async def owned() -> None:
            with matrix_logging_scope():
                entered.set()
                await release.wait()
                logging.getLogger("peewee").warning("private-owned")
        with self.assertLogs(level="DEBUG") as captured:
            task = asyncio.create_task(owned())
            await entered.wait()
            logging.getLogger("peewee").warning("unrelated-task-visible")
            release.set()
            await task
        self.assertNotIn("private-owned", "\n".join(captured.output))
        self.assertIn("unrelated-task-visible", "\n".join(captured.output))

    async def test_restores_user_configuration_when_nested_scope_fails(self) -> None:
        """Given user logger state; When nested ownership fails; Then restore only own filters."""
        logger = logging.getLogger("nio.crypto.log")
        previous = (tuple(logger.filters), tuple(logger.handlers), logger.level,
                    logger.disabled, logger.propagate)
        with self.assertLogs(level="DEBUG") as captured:
            with matrix_logging_scope():
                with self.assertRaises(RuntimeError), matrix_logging_scope():
                    raise RuntimeError("synthetic-failure")
                logger.error("private-outer-still-owned")
            logger.warning("after-visible")
        self.assertNotIn("private-outer-still-owned", "\n".join(captured.output))
        self.assertIn("after-visible", "\n".join(captured.output))
        self.assertEqual((tuple(logger.filters), tuple(logger.handlers), logger.level,
                          logger.disabled, logger.propagate), previous)
