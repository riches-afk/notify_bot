from typing import Protocol

from relay_engine.domain.llm import LlmReply


class LlmService(Protocol):
    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply: ...
