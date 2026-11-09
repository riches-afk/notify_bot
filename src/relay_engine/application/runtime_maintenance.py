import asyncio

from relay_engine.application.runtime_support import RuntimeSettings
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import open_maintenance_repository


async def maintain(
    settings: SqliteSettings, stopped: asyncio.Event, *, retention_days: int,
    timing: RuntimeSettings, tasks: RuntimeTasks,
) -> None:
    if stopped.is_set():
        return
    async with open_maintenance_repository(settings) as repository:
        completed = False
        try:
            while not stopped.is_set():
                await timing.wait(stopped, timing.retention_seconds)
                if stopped.is_set():
                    break
                cutoff = max(0, timing.clock() - retention_days * 86_400_000)
                for _ in range(10):
                    if stopped.is_set():
                        break
                    removed = await repository.retain(cutoff, limit=100)
                    if removed < 100:
                        break
            completed = True
        finally:
            tasks.capture(completed)
