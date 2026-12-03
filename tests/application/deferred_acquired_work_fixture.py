from __future__ import annotations

import asyncio

from relay_engine.application import acquired_work
from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.application.source_runner import SourceRunner
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from tests.application.source_runner_fixture import SourceRunnerFixture


class ControlledDeferredAcquisition:
    """Hold raw observations and mutable barriers; render only after completion is released."""

    def __init__(self, observations: tuple[str, ...] = ("first", "second", "third")) -> None:
        self.observations = observations
        self.checkpoints: list[JsonValue] = []
        self.entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.error: (
            RuntimeError | TimeoutError | SourceError | StorageError | ValueConstraintError | None
        ) = None

    async def acquire(self, checkpoint: JsonValue) -> acquired_work.DeferredWork:
        self.checkpoints.append(checkpoint)
        return acquired_work.DeferredWork(
            observed_event_count=len(self.observations), complete=self.complete,
        )

    async def complete(self) -> SourceBatch:
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancel_requested.set()
            await self.release.wait()
        self.finished.set()
        if self.error is not None:
            raise self.error
        return SourceBatch(
            events=(SourceEvent(
                external_id="final", content=TextContent(text="finalized digest"),
            ),),
            has_checkpoint=True, checkpoint="finalized",
        )


class DeferredAcquiredWorkFixture(SourceRunnerFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.work = ControlledDeferredAcquisition()
        self.diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)

    def deferred_runner(self) -> SourceRunner:
        return SourceRunner(
            self.source, self.repository, self.binding, acquire=self.work.acquire,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=lambda: self.notifications.append("committed"), reporter=self.reports,
            diagnostics=self.diagnostics,
        )

    async def begin(self, runner: SourceRunner) -> asyncio.Task[None]:
        running = asyncio.create_task(runner.run_once())
        work = self.work

        async def cleanup() -> None:
            work.release.set()
            await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)

        self.addAsyncCleanup(cleanup)
        entered = asyncio.create_task(work.entered.wait())
        try:
            await asyncio.wait_for(asyncio.wait(
                (running, entered), return_when=asyncio.FIRST_COMPLETED,
            ), 5)
        finally:
            entered.cancel()
            await asyncio.gather(entered, return_exceptions=True)
        if running.done():
            running.result()
        self.assertTrue(work.entered.is_set(), "deferred completion did not start")
        return running
