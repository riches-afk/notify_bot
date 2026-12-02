from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import dataclass, replace
from time import monotonic
from typing import TYPE_CHECKING, Final, assert_never

from relay_engine.application.polling_tasks import collect
from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.contracts.polling import PollingReport, PollingReporter
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket_rendering import (
    ChildTitleReplacement,
    ParentTitleReplacement,
    ParentTitleSlot,
    PreparedObservation,
    render_replacements,
)
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService

_LOGGER: Final = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _ParentOutcome:
    value: tuple[ParentTitleReplacement, tuple[str, str, str]] | SummaryShorteningDetail
    input_bytes: int | None
    reply_bytes: int | None
    duration_ms: int
    remaining_seconds: float


async def shorten_observation(
    observation: PreparedObservation, service: LlmService, *, system_prompt: str, node: str,
    timeout_seconds: float, source_id: str, reporter: PollingReporter | None,
    cache: PolymarketShorteningCache | None = None,
    max_concurrency: int = 1,
) -> SourceBatch:
    """Bound parent calls locally, reduce by rank, and drain all owned work before propagating."""
    if cache is not None:
        cache.require_service(service)
    original = observation.original_batch
    plan = observation.render_plan
    if not original.events or plan is None or not plan.parents:
        return original
    parents = plan.parents

    from relay_engine.domain.polymarket_shortening import (
        build_shortening_prompt,
        parse_shortening_reply,
    )
    from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError

    replacements = [ParentTitleReplacement(parent.ordinal, parent.title, tuple(
        ChildTitleReplacement(child.ordinal, child.label) for child in parent.children
    )) for parent in parents]
    result = original
    loop = asyncio.get_running_loop()

    async def run_parent(parent: ParentTitleSlot) -> _ParentOutcome:
        started = monotonic()
        admitted = loop.time()
        input_bytes: int | None = None
        reply_bytes: int | None = None

        async def shorten() -> tuple[ParentTitleReplacement, tuple[str, str, str]]:
            nonlocal input_bytes, reply_bytes
            prompt = build_shortening_prompt(parent, system_prompt=system_prompt)
            input_bytes = len(system_prompt.encode("utf-8")) + len(prompt.encode("utf-8"))
            key = (node, system_prompt, prompt)
            replacement = cache.get(key) if cache is not None else None
            if replacement is not None:
                return replace(replacement, ordinal=parent.ordinal), key

            from relay_engine.domain.llm import LlmError

            try:
                reply = await service.complete(prompt, system=system_prompt, node=node)
            except LlmError as error:
                raise SummaryShorteningError(SummaryShorteningDetail(
                    stage="call", failure_code="llm_error", code=error.code,
                    status_code=error.status_code,
                )) from None
            try:
                reply_bytes = len(reply.text.encode("utf-8"))
            except UnicodeEncodeError:
                reply_bytes = None
            if reply.complete is not True or reply.finish_reason != "stop":
                raise SummaryShorteningError(SummaryShorteningDetail(
                    stage="reply", failure_code="incomplete_reply",
                    field="complete" if reply.complete is not True else "finish_reason",
                ))
            return parse_shortening_reply(parent, reply.text), key

        deadline = asyncio.timeout(timeout_seconds)
        value: tuple[ParentTitleReplacement, tuple[str, str, str]] | SummaryShorteningDetail
        try:
            async with deadline:
                task = asyncio.create_task(shorten())
                settled = asyncio.gather(task, return_exceptions=True)
                try:
                    await asyncio.shield(settled)
                except asyncio.CancelledError as cancellation:
                    task.cancel()
                    await collect(task)
                    if not task.cancelled():
                        try:
                            task.result()
                        except SummaryShorteningError:
                            raise cancellation from None
                    raise
                value = task.result()
        except TimeoutError as error:
            if task.done() and not task.cancelled() and task.exception() is error:
                raise
            if not deadline.expired():
                raise
            value = SummaryShorteningDetail(stage="call", failure_code="call_timeout")
        except SummaryShorteningError as error:
            value = error.detail
        return _ParentOutcome(
            value, input_bytes, reply_bytes, int((monotonic() - started) * 1000),
            max(0.0, timeout_seconds - (loop.time() - admitted)),
        )

    def apply(index: int, outcome: _ParentOutcome) -> None:
        nonlocal result
        duration_ms = outcome.duration_ms
        match outcome.value:
            case (ParentTitleReplacement() as replacement, key):
                render_started = loop.time()
                rendered: SourceBatch | SummaryShorteningDetail
                try:
                    rendered = render_replacements(observation, (
                        *replacements[:index], replacement, *replacements[index + 1:],
                    ))
                except SourceError as error:
                    if error.code != "limit":
                        raise
                    rendered = SummaryShorteningDetail(stage="render", failure_code="render_limit")
                render_seconds = loop.time() - render_started
                duration_ms += int(render_seconds * 1000)
                if render_seconds >= outcome.remaining_seconds:
                    rendered = SummaryShorteningDetail(stage="call", failure_code="call_timeout")
                match rendered:
                    case SourceBatch():
                        if cache is not None:
                            cache.put(key, replacement)
                        replacements[index] = replacement
                        result = rendered
                        return
                    case SummaryShorteningDetail():
                        detail = rendered
                    case unreachable:
                        assert_never(unreachable)
            case SummaryShorteningDetail():
                detail = outcome.value
            case unreachable:
                assert_never(unreachable)
        parent = parents[index]
        detail = replace(
            detail, duration_ms=duration_ms,
            parent_slot=parent.ordinal, parent_count=1, child_count=len(parent.children),
            input_bytes=(
                outcome.input_bytes if outcome.input_bytes is not None else detail.input_bytes
            ),
            reply_bytes=(
                outcome.reply_bytes if outcome.reply_bytes is not None else detail.reply_bytes
            ),
        )
        if reporter is None:
            _LOGGER.error(
                "summary_shortening_fallback source_id=%s fallback=true detail=%s",
                source_id, detail,
            )
        else:
            reporter.emit(PollingReport(source_id, "summary_shortening_fallback", detail=detail))

    tasks: list[asyncio.Task[_ParentOutcome]] = []
    pending: set[int] = set()
    completed: asyncio.Queue[int] = asyncio.Queue()
    ready: dict[int, _ParentOutcome] = {}
    failure: BaseException | None = None

    def finished(task: asyncio.Task[_ParentOutcome]) -> None:
        nonlocal failure
        index = tasks.index(task)
        pending.remove(index)
        if not task.cancelled():
            error = task.exception()
            if error is not None and failure is None:
                failure = error
        completed.put_nowait(index)

    next_rank = 0
    limit = min(max_concurrency, len(parents))
    completed_normally = False
    try:
        while next_rank < len(parents):
            if failure is not None:
                raise failure
            while not completed.empty():
                index = completed.get_nowait()
                ready[index] = tasks[index].result()
            while next_rank in ready:
                apply(next_rank, ready.pop(next_rank))
                next_rank += 1
            while len(pending) < limit and len(tasks) < len(parents):
                task = asyncio.create_task(run_parent(parents[len(tasks)]))
                pending.add(len(tasks))
                tasks.append(task)
                task.add_done_callback(finished)
            if next_rank < len(parents):
                index = await completed.get()
                if failure is not None:
                    raise failure
                ready[index] = tasks[index].result()
        completed_normally = True
        return result
    finally:
        primary = None if completed_normally else sys.exception()
        cancellation: asyncio.CancelledError | None
        match primary:
            case None | asyncio.CancelledError():
                cancellation = primary
            case BaseException():
                cancellation = None
                if failure is None:
                    failure = primary
            case unreachable:
                assert_never(unreachable)
        for index in pending:
            tasks[index].cancel()
        for task in tasks:
            interrupted = await collect(task)
            if cancellation is None:
                cancellation = interrupted
        if failure is not None:
            raise failure
        if cancellation is not None:
            raise cancellation
