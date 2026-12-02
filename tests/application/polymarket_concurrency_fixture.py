import asyncio
import json
from collections.abc import Callable
from typing import assert_never

from relay_engine.domain.llm import LlmError, LlmReply
from relay_engine.domain.models import SourceBatch
from tests.application.polymarket_per_event_fixture import REPLIES, REQUESTS
from tests.application.polymarket_summary_llm_fixture import reply


class ParentCall:
    """Expose admission, cancellation and physical finish independently for each parent."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.finished = asyncio.Event()
        self.cancellations = 0


class ConcurrentService:
    """Record physical overlap while the test controls each request's completion."""

    def __init__(
        self, outcomes: tuple[LlmReply | LlmError | RuntimeError | TimeoutError, ...] | None = None,
    ) -> None:
        self.outcomes = outcomes if outcomes is not None else tuple(reply(text) for text in REPLIES)
        self.parents = tuple(ParentCall() for _ in REPLIES)
        self.admissions: asyncio.Queue[int] = asyncio.Queue()
        self.active: list[int] = []
        self.peak = 0

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        request = json.loads(prompt)
        index = next(i for i, expected in enumerate(REQUESTS) if json.loads(expected) == request)
        parent = self.parents[index]
        self.active.append(index)
        self.peak = max(self.peak, len(self.active))
        self.admissions.put_nowait(index)
        parent.entered.set()
        try:
            try:
                await parent.release.wait()
            except asyncio.CancelledError:
                parent.cancellations += 1
                parent.cancel_requested.set()
                await parent.release.wait()
            match self.outcomes[index]:
                case LlmReply() as result:
                    return result
                case LlmError() | RuntimeError() | TimeoutError() as error:
                    raise error
                case unreachable:
                    assert_never(unreachable)
        finally:
            self.active.remove(index)
            parent.finished.set()


class AdvancingClock:
    """Advance integration deadlines independently of physical completion barriers."""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self.monotonic = monotonic
        self.elapsed = 0.0

    def time(self) -> float:
        return self.monotonic() + self.elapsed


class FalsyFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


async def settle_concurrent(service: ConcurrentService, running: asyncio.Task[SourceBatch]) -> None:
    for parent in service.parents:
        parent.release.set()
    await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)
