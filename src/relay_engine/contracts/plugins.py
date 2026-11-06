from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from relay_engine.contracts.client import Client
from relay_engine.contracts.processing import Processor
from relay_engine.contracts.source import Source
from relay_engine.domain.models import ContentKind

type PluginAdapter = Source | Processor | Client


@dataclass(frozen=True, slots=True)
class SourcePluginCapabilities:
    output_content_kinds: frozenset[ContentKind]


@dataclass(frozen=True, slots=True)
class ProcessorPluginCapabilities:
    input_content_kinds: frozenset[ContentKind]
    output_content_kinds: frozenset[ContentKind]


@dataclass(frozen=True, slots=True)
class ClientPluginCapabilities:
    accepted_content_kinds: frozenset[ContentKind]


type PluginCapabilities = (
    SourcePluginCapabilities | ProcessorPluginCapabilities | ClientPluginCapabilities
)


@runtime_checkable
class PluginFactory[Config, Adapter](Protocol):
    @property
    def api_version(self) -> int: ...

    @property
    def distribution_version(self) -> str: ...

    @property
    def options_schema(self) -> type[Config]: ...

    @property
    def capabilities(self) -> PluginCapabilities: ...

    def create(self, config: Config) -> Adapter: ...
