from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Final

from relay_engine.application.polling_tasks import collect
from relay_engine.contracts.polling import PollingReport, PollingReporter
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polymarket_rendering import PreparedObservation
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService

_LOGGER: Final = logging.getLogger(__name__)


async def shorten_observation(
    observation: PreparedObservation, service: LlmService, *, node: str,
    timeout_seconds: float, source_id: str, reporter: PollingReporter | None,
) -> SourceBatch:
    """Select one validated title patch, draining inference before any safe identity fallback."""
    original = observation.original_batch
    plan = observation.render_plan
    if not original.events or plan is None or not plan.parents:
        return original

    from relay_engine.domain.polymarket_shortening import (
        POLYMARKET_SHORTENING_SYSTEM_PROMPT,
        build_shortening_prompt,
        parse_shortening_reply,
    )
    from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError

    started = monotonic()
    input_bytes: int | None = None
    reply_bytes: int | None = None

    async def shorten() -> SourceBatch:
        nonlocal input_bytes, reply_bytes
        prompt = build_shortening_prompt(observation)
        input_bytes = len(POLYMARKET_SHORTENING_SYSTEM_PROMPT.encode("utf-8")) + len(
            prompt.encode("utf-8"),
        )

        from relay_engine.domain.llm_errors import LlmError

        try:
            reply = await service.complete(
                prompt, system=POLYMARKET_SHORTENING_SYSTEM_PROMPT, node=node,
            )
        except LlmError as error:
            raise SummaryShorteningError(SummaryShorteningDetail(
                stage="call", failure_code="llm_error", code=error.code,
                status_code=error.status_code, attempts=error.attempts,
                retryable=error.retryable, stop_reason=error.stop_reason,
                last_error_code=error.last_error_code,
                retry_after_seconds=error.retry_after_seconds,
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
        return parse_shortening_reply(observation, reply.text)

    deadline = asyncio.timeout(timeout_seconds)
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
            result = task.result()
    except TimeoutError as error:
        if task.done() and not task.cancelled() and task.exception() is error:
            raise
        if not deadline.expired():
            raise
        detail = SummaryShorteningDetail(stage="call", failure_code="call_timeout")
    except SummaryShorteningError as error:
        detail = error.detail
    else:
        return result

    detail = replace(
        detail, duration_ms=int((monotonic() - started) * 1000),
        parent_count=len(plan.parents),
        child_count=sum(len(parent.children) for parent in plan.parents),
        input_bytes=input_bytes if input_bytes is not None else detail.input_bytes,
        reply_bytes=reply_bytes if reply_bytes is not None else detail.reply_bytes,
    )
    if reporter is None:
        _LOGGER.error(
            "summary_shortening_fallback source_id=%s fallback=true detail=%s", source_id, detail,
        )
    else:
        reporter.emit(PollingReport(source_id, "summary_shortening_fallback", detail=detail))
    return original
