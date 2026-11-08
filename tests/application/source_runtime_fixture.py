import asyncio
import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry


class EmptyOptions(BaseModel):
    pass


@dataclass(slots=True)
class RecordingSource:
    name: str
    events: list[str]
    gate: asyncio.Event | None = None
    started: asyncio.Event = field(default_factory=asyncio.Event)
    failure: RuntimeError | None = None

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        self.events.append("fetch:" + self.name)
        return SourceBatch(events=())

    async def aclose(self) -> None:
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        self.events.append("close:" + self.name)
        if self.failure is not None:
            raise self.failure


@dataclass(slots=True)
class RecordingSourceFactory:
    events: list[str] = field(default_factory=list)
    sources: list[RecordingSource] = field(default_factory=list)
    fail_at: int | None = None
    options_schema: type[EmptyOptions] = EmptyOptions
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"json"}))

    def create(self, config: EmptyOptions) -> RecordingSource:
        index = len(self.sources)
        if index == self.fail_at:
            raise LookupError("synthetic factory defect")
        source = RecordingSource(str(index), self.events)
        self.sources.append(source)
        self.events.append("create:" + source.name)
        return source


class RecordingSecrets:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = {} if values is None else values
        self.lookups: list[str] = []

    def get(self, name: str) -> str:
        self.lookups.append(name)
        from relay_engine.infrastructure.secrets import SecretResolver

        return SecretResolver(self.values).get(name)


def source_configuration(
    sources: list[dict[str, JsonValue]], registry: Registry | None = None,
) -> ParsedConfiguration:
    return parse_configuration(
        json.dumps({"schema_version": 1, "sources": sources}),
        builtin_registry() if registry is None else registry,
        {"POLL_AUTH": "names-only-placeholder"},
    )


def http_config(identifier: str = "feed") -> dict[str, JsonValue]:
    return {
        "id": identifier, "plugin": "http_json_poll", "interval_seconds": 7,
        "timeout_seconds": 3, "dedup": {"mode": "content_window", "window_seconds": 10},
        "options": {"url": "https://unused.invalid", "content_path": "payload",
                    "content_kind": "json", "headers": {"Authorization": "${ENV:POLL_AUTH}"}},
    }
