import asyncio
from datetime import UTC, datetime, timedelta
from typing import Literal

from relay_engine.contracts.scheduler import PollOperation
from relay_engine.infrastructure.scheduler_api import (
    AsyncIOScheduler,
    Job,
    SchedulerEvent,
)


async def callbacks() -> None:
    for _ in range(6):
        barrier = asyncio.Event()
        asyncio.get_running_loop().call_soon(barrier.set)
        await barrier.wait()


class RecordingScheduler(AsyncIOScheduler):
    def __init__(self) -> None:
        super().__init__()
        self.jobs: list[Job] = []
        self.shutdown_calls = 0
        self.shutdown_requested = asyncio.Event()
        self.hold_shutdown = False

    def add_job(
        self, func: PollOperation, trigger: Literal["interval"], *, seconds: int,
        id: str, name: str, max_instances: int, coalesce: bool,
        misfire_grace_time: int,
    ) -> Job:
        job = super().add_job(
            func, trigger, seconds=seconds, id=id, name=name,
            max_instances=max_instances, coalesce=coalesce,
            misfire_grace_time=misfire_grace_time,
        )
        self.jobs.append(job)
        return job

    def shutdown(self, wait: bool = True) -> None:
        self.shutdown_calls += 1
        self.shutdown_requested.set()
        if not self.hold_shutdown:
            super().shutdown(wait)

    def release_shutdown(self) -> None:
        super().shutdown(wait=True)

    def fire(self, index: int = 0, *, age_seconds: float = 0) -> None:
        self.jobs[index].modify(
            next_run_time=datetime.now(UTC) - timedelta(seconds=age_seconds),
        )

    async def event(self, code: int, action: PollOperation) -> None:
        happened = asyncio.Event()

        def listener(event: SchedulerEvent) -> None:
            happened.set()

        self.add_listener(listener, code)
        try:
            await action()
            await asyncio.wait_for(happened.wait(), 5)
        finally:
            self.remove_listener(listener)
