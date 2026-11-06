import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.runtime import Runtime


class RuntimeTests(IsolatedAsyncioTestCase):
    async def test_leaves_no_tasks_when_empty_runtime_finishes(self) -> None:
        """Given an empty runtime; When it finishes; Then no background tasks remain."""
        runtime = Runtime()

        await runtime.run()

        self.assertEqual(asyncio.all_tasks(), {asyncio.current_task()})
