from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from relay_engine.contracts.llm import LlmService
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.infrastructure.llm_config import load_llm_configuration
from relay_engine.infrastructure.llm_service import open_llm_service


@asynccontextmanager
async def open_llm(
    config_path: Path, *, environment: Mapping[str, str] | None = None,
    debug_sink: LlmDebugSink | None = None,
) -> AsyncIterator[LlmService]:
    """Own an independent LLM service; callers drain completion tasks before context exit."""
    resolved = load_llm_configuration(config_path, environment)
    async with open_llm_service(resolved, debug_sink=debug_sink) as service:
        yield service
