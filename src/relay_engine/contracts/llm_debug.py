from typing import Protocol

from relay_engine.domain.llm_debug import LlmDebugRecord


class LlmDebugSink(Protocol):
    async def publish_llm_debug(self, record: LlmDebugRecord) -> None: ...
