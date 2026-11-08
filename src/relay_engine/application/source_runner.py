import asyncio
from collections.abc import Callable, Coroutine

from relay_engine.contracts.polling import PollingReport, PollingReporter, PollingRepository
from relay_engine.contracts.source import PollingSource
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.polling import PollBinding, SourceError
from relay_engine.domain.repository import BatchCommit


async def _cancellable[Result](operation: Coroutine[None, None, Result]) -> Result:
    task = asyncio.create_task(operation)
    collector = asyncio.gather(task, return_exceptions=True)
    try:
        await asyncio.shield(collector)
    except asyncio.CancelledError:
        task.cancel()
        while not collector.done():
            try:
                await asyncio.shield(collector)
            except asyncio.CancelledError:
                continue
        raise
    return task.result()


class SourceRunner:
    def __init__(
        self, source: PollingSource, repository: PollingRepository[DedupPolicy],
        binding: PollBinding, *, backlog_soft_limit: int, backlog_hard_limit: int,
        on_committed: Callable[[], None], reporter: PollingReporter,
    ) -> None:
        self._source = source
        self._repository = repository
        self._binding = binding
        self._backlog_soft_limit = backlog_soft_limit
        self._backlog_hard_limit = backlog_hard_limit
        self._on_committed = on_committed
        self._reporter = reporter
        self._active = False
        self._stopped = False
        self._paused = False

    async def run_once(self) -> None:
        if self._stopped or self._active:
            return
        self._active = True
        try:
            await self._poll()
        finally:
            self._active = False

    def stop(self) -> None:
        self._stopped = True

    async def _poll(self) -> None:
        source_id = self._binding.source_id
        backlog = await _cancellable(self._repository.count_backlog())
        if backlog >= self._backlog_hard_limit:
            self._paused = True
            self._reporter.emit(PollingReport(source_id, "backlog_hard", backlog=backlog))
            return
        if backlog >= self._backlog_soft_limit:
            self._paused = True
            self._reporter.emit(PollingReport(source_id, "backlog_soft", backlog=backlog))
            return
        if self._paused:
            self._paused = False
            self._reporter.emit(PollingReport(source_id, "backlog_resumed", backlog=backlog))
        checkpoint = await _cancellable(self._repository.get_checkpoint(source_id))
        deadline = asyncio.timeout(self._binding.timeout_seconds)
        try:
            async with deadline:
                batch = await _cancellable(self._source.fetch(checkpoint))
        except TimeoutError:
            if not deadline.expired():
                raise
            self._reporter.emit(PollingReport(source_id, "fetch_timeout"))
            return
        except SourceError as error:
            self._reporter.emit(PollingReport(source_id, "poll_failed", reason=error.code))
            return
        commit = BatchCommit(
            source_id, batch, self._binding.config_hash, self._binding.dedup_policy,
        )
        try:
            await _cancellable(self._repository.commit_batch(commit))
        except ValueConstraintError:
            self._reporter.emit(PollingReport(source_id, "poll_failed", reason="mapping"))
            return
        self._on_committed()
        self._reporter.emit(PollingReport(source_id, "poll_ok"))
