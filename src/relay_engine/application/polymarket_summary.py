from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Final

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


async def shorten_observation(
    observation: PreparedObservation, service: LlmService, *, system_prompt: str, node: str,
    timeout_seconds: float, source_id: str, reporter: PollingReporter | None,
    cache: PolymarketShorteningCache | None = None,
) -> SourceBatch:
    """Shorten each parent independently, draining every call before continuing or propagating."""
    if cache is not None:
        cache.require_service(service)
    original = observation.original_batch
    plan = observation.render_plan
    if not original.events or plan is None or not plan.parents:
        return original

    from relay_engine.domain.polymarket_shortening import (
        build_shortening_prompt,
        parse_shortening_reply,
    )
    from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError

    replacements = [ParentTitleReplacement(parent.ordinal, parent.title, tuple(
        ChildTitleReplacement(child.ordinal, child.label) for child in parent.children
    )) for parent in plan.parents]
    result = original
    for index, parent in enumerate(plan.parents):
        started = monotonic()
        input_bytes: int | None = None
        reply_bytes: int | None = None

        async def shorten(
            parent: ParentTitleSlot = parent, index: int = index,
        ) -> tuple[ParentTitleReplacement, SourceBatch, tuple[str, str, str]]:
            nonlocal input_bytes, reply_bytes
            prompt = build_shortening_prompt(parent, system_prompt=system_prompt)
            input_bytes = len(system_prompt.encode("utf-8")) + len(prompt.encode("utf-8"))
            key = (node, system_prompt, prompt)
            replacement = cache.get(key) if cache is not None else None

            from relay_engine.domain.llm import LlmError

            if replacement is None:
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
                replacement = parse_shortening_reply(parent, reply.text)
            else:
                replacement = replace(replacement, ordinal=parent.ordinal)
            candidates = (*replacements[:index], replacement, *replacements[index + 1:])
            try:
                return replacement, render_replacements(observation, candidates), key
            except SourceError as error:
                if error.code != "limit":
                    raise
            raise SummaryShorteningError(SummaryShorteningDetail(
                stage="render", failure_code="render_limit",
            ))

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
                replacement, candidate, key = task.result()
        except TimeoutError as error:
            if task.done() and not task.cancelled() and task.exception() is error:
                raise
            if not deadline.expired():
                raise
            detail = SummaryShorteningDetail(stage="call", failure_code="call_timeout")
        except SummaryShorteningError as error:
            detail = error.detail
        else:
            if cache is not None:
                cache.put(key, replacement)
            replacements[index] = replacement
            result = candidate
            continue

        detail = replace(
            detail, duration_ms=int((monotonic() - started) * 1000),
            parent_slot=parent.ordinal, parent_count=1, child_count=len(parent.children),
            input_bytes=input_bytes if input_bytes is not None else detail.input_bytes,
            reply_bytes=reply_bytes if reply_bytes is not None else detail.reply_bytes,
        )
        if reporter is None:
            _LOGGER.error(
                "summary_shortening_fallback source_id=%s fallback=true detail=%s",
                source_id, detail,
            )
        else:
            reporter.emit(PollingReport(source_id, "summary_shortening_fallback", detail=detail))
    return result
