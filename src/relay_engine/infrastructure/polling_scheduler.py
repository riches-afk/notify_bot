import asyncio
import re
from datetime import UTC
from typing import Final

from relay_engine.contracts.scheduler import PollJob
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SchedulerError, SchedulerErrorCode
from relay_engine.infrastructure.scheduler_api import (
    EVENT_JOB_ERROR,
    EVENT_SCHEDULER_SHUTDOWN,
    AsyncIOExecutor,
    AsyncIOScheduler,
    MemoryJobStore,
    SchedulerEvent,
)

_SOURCE_ID: Final = re.compile(r"[A-Za-z0-9_-]+")


class ApsPollingScheduler:
    def __init__(self) -> None:
        self._scheduler = AsyncIOScheduler(
            jobstores={"default": MemoryJobStore()},
            executors={"default": AsyncIOExecutor()}, timezone=UTC,
        )
        self._source_ids: set[str] = set()
        self._started = False
        self._paused = False
        self._failure: SchedulerErrorCode | None = None
        self._failed = asyncio.Event()
        self._shutdown_ack = asyncio.Event()
        self._closing: asyncio.Task[None] | None = None
        self._close_result: asyncio.Future[tuple[None | BaseException]] | None = None
        self._operations: set[asyncio.Future[tuple[None | BaseException]]] = set()
        self._scheduler.add_listener(
            self._on_event, EVENT_SCHEDULER_SHUTDOWN | EVENT_JOB_ERROR,
        )

    def add(self, job: PollJob) -> None:
        if self._started or self._closing is not None:
            raise ValueConstraintError("poll jobs can only be added before start")
        if _SOURCE_ID.fullmatch(job.source_id) is None:
            raise ValueConstraintError("poll source id must be a valid identifier")
        if job.source_id in self._source_ids:
            raise ValueConstraintError("poll source id is already registered")

        async def callback() -> None:
            await self._invoke(job)

        try:
            self._scheduler.add_job(
                callback, "interval", seconds=job.interval_seconds, id=job.source_id,
                name=job.source_id, max_instances=1, coalesce=True, misfire_grace_time=1,
            )
        except OverflowError:
            raise ValueConstraintError("poll interval exceeds scheduler bounds") from None
        self._source_ids.add(job.source_id)

    def start(self) -> None:
        if self._started or self._closing is not None:
            raise ValueConstraintError("poll scheduler cannot be started in its current state")
        try:
            self._scheduler.start()
        except RuntimeError:
            raise SchedulerError("callback") from None
        self._started = True

    def pause(self) -> None:
        if not self._started or self._closing is not None or self._shutdown_ack.is_set():
            raise ValueConstraintError("poll scheduler cannot be paused in its current state")
        self._paused = True
        self._scheduler.pause()

    async def wait_failure(self) -> None:
        await self._failed.wait()
        assert self._failure is not None
        raise SchedulerError(self._failure) from None

    async def aclose(self) -> None:
        if self._closing is None:
            self._paused = True
            self._closing = asyncio.create_task(self._close())
            self._close_result = asyncio.gather(self._closing, return_exceptions=True)
        assert self._close_result is not None
        cancelled = False
        while not self._close_result.done():
            try:
                await asyncio.shield(self._close_result)
            except asyncio.CancelledError:
                cancelled = True
        self._closing.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _close(self) -> None:
        try:
            if self._started and not self._shutdown_ack.is_set():
                self._scheduler.shutdown(wait=True)
                await self._shutdown_ack.wait()
            if self._operations:
                await asyncio.gather(*tuple(self._operations), return_exceptions=True)
        finally:
            self._scheduler.remove_listener(self._on_event)

    async def _invoke(self, job: PollJob) -> None:
        if self._paused:
            return

        async def operation() -> None:
            await job.operation()

        task = asyncio.create_task(operation())
        collector = asyncio.gather(task, return_exceptions=True)
        self._operations.add(collector)
        interrupted = False
        try:
            while not collector.done():
                try:
                    await asyncio.shield(collector)
                except asyncio.CancelledError:
                    if not interrupted:
                        task.cancel()
                        interrupted = True
            collector.result()
            if task.cancelled():
                if self._closing is None and not self._shutdown_ack.is_set():
                    self._signal("job")
            elif task.exception() is not None:
                self._signal("job")
        finally:
            self._operations.discard(collector)

    def _on_event(self, event: SchedulerEvent) -> None:
        if event.code == EVENT_SCHEDULER_SHUTDOWN:
            self._shutdown_ack.set()
            if self._closing is None:
                self._signal("shutdown")
        elif event.code == EVENT_JOB_ERROR and self._closing is None:
            self._signal("callback")

    def _signal(self, code: SchedulerErrorCode) -> None:
        if self._failure is None:
            self._failure = code
            self._paused = True
            self._failed.set()
            if self._scheduler.running:
                self._scheduler.pause()
