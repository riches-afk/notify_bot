import asyncio

from relay_engine.application.acquired_work import AcquiredWork
from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.application.source_runner import SourceRunner
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from tests.application.source_runner_fixture import SourceRunnerFixture, turn


class ControlledAcquisition:
    """Mutable barriers hold acquisition and completion independently through physical drain."""

    def __init__(self, original: SourceBatch) -> None:
        self.original = original
        self.selected = SourceBatch(
            events=(SourceEvent(external_id="item", content=TextContent(text="selected")),),
            has_checkpoint=True, checkpoint="completed",
        )
        self.checkpoints: list[JsonValue] = []
        self.acquiring = asyncio.Event()
        self.acquisition_release = asyncio.Event()
        self.acquisition_release.set()
        self.entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.cancellations = 0
        self.error: (
            RuntimeError | TimeoutError | SourceError | StorageError | ValueConstraintError | None
        ) = None

    async def acquire(self, checkpoint: JsonValue) -> AcquiredWork:
        self.checkpoints.append(checkpoint)
        self.acquiring.set()
        await self.acquisition_release.wait()
        return AcquiredWork(self.original, self.complete)

    async def complete(self) -> SourceBatch:
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancellations += 1
            self.cancel_requested.set()
            await self.release.wait()
        self.finished.set()
        if self.error is not None:
            raise self.error
        return self.selected


class AcquiredWorkFixture(SourceRunnerFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.work = ControlledAcquisition(self.source.batch)
        self.diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)

    def acquired_runner(self) -> SourceRunner:
        return SourceRunner(
            self.source, self.repository, self.binding, acquire=self.work.acquire,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=lambda: self.notifications.append("committed"), reporter=self.reports,
            diagnostics=self.diagnostics,
        )

    def poll(self, runner: SourceRunner) -> asyncio.Task[None]:
        running = asyncio.create_task(runner.run_once())

        async def cleanup() -> None:
            self.work.acquisition_release.set()
            self.work.release.set()
            await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)

        self.addAsyncCleanup(cleanup)
        return running

    async def begin(self, runner: SourceRunner) -> asyncio.Task[None]:
        running = self.poll(runner)
        await asyncio.wait_for(self.work.entered.wait(), 5)
        return running

    async def assert_overlap_skipped(self, runner: SourceRunner) -> None:
        overlapping = self.poll(runner)
        await turn()
        self.assertTrue(overlapping.done())
        overlapping.result()
