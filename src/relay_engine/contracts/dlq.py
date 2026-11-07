from typing import Protocol

from relay_engine.domain.dlq import (
    DeadLetterDetail,
    DeadLetterSummary,
    RequeueContext,
    RequeueRequest,
    RequeueResult,
)


class DlqReader(Protocol):
    async def list_dead_letters(self, *, limit: int) -> tuple[DeadLetterSummary, ...]: ...

    async def show_dead_letter(self, dead_letter_id: str) -> DeadLetterDetail | None: ...


class DlqAdministrator(Protocol):
    async def read_requeue_context(self, dead_letter_id: str) -> RequeueContext | None: ...

    async def requeue(self, request: RequeueRequest) -> RequeueResult: ...
