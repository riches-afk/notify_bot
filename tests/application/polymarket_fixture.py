from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from relay_engine.application.source_runtime import OwnedPollingSource, open_source_runtime
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.registry import Registry
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.application.ws_supervisor_fixture import StreamReports


def polymarket_config() -> dict[str, JsonValue]:
    return {"id": "top10", "plugin": "polymarket_top10", "interval_seconds": 3600, "options": {}}


@asynccontextmanager
async def runtime_sources(
    parsed: ParsedConfiguration, streaming: bool, registry: Registry | None = None,
) -> AsyncIterator[tuple[OwnedPollingSource, ...]]:
    if streaming:
        async with open_streaming_source_runtime(
            parsed, secrets=RecordingSecrets(), reporter=StreamReports(), registry=registry,
            max_decoded_response_bytes=4096,
        ) as sources:
            yield sources.polling
    else:
        async with open_source_runtime(
            parsed, secrets=RecordingSecrets(), registry=registry, max_decoded_response_bytes=4096,
        ) as polling:
            yield polling
