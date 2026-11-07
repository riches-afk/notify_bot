from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from relay_engine.contracts.plugins import ProcessorPluginCapabilities
from relay_engine.contracts.processing import Processor
from relay_engine.domain.models import ContentKind
from relay_engine.domain.processor_options import (
    CompactOptions,
    JsonFieldOptions,
    JsonToTextOptions,
    KeywordOptions,
    PrefixOptions,
    ReplaceOptions,
)
from relay_engine.processing.processors import (
    JsonCompact,
    JsonFieldFilter,
    JsonToText,
    KeywordFilter,
    TextPrefix,
    TextReplace,
)


@dataclass(frozen=True, slots=True)
class ProcessorFactory[Options]:
    options_schema: type[Options]
    capabilities: ProcessorPluginCapabilities
    builder: Callable[[Options], Processor]
    api_version: int = 1
    distribution_version: str = "0.1.0"

    def create(self, config: Options) -> Processor:
        return self.builder(config)


_TEXT: Final[frozenset[ContentKind]] = frozenset({"text"})
_JSON: Final[frozenset[ContentKind]] = frozenset({"json"})

KEYWORD_FILTER_FACTORY: Final = ProcessorFactory(
    KeywordOptions, ProcessorPluginCapabilities(_TEXT, _TEXT), KeywordFilter
)
JSON_FIELD_FILTER_FACTORY: Final = ProcessorFactory(
    JsonFieldOptions, ProcessorPluginCapabilities(_JSON, _JSON), JsonFieldFilter
)
TEXT_REPLACE_FACTORY: Final = ProcessorFactory(
    ReplaceOptions, ProcessorPluginCapabilities(_TEXT, _TEXT), TextReplace
)
JSON_TO_TEXT_FACTORY: Final = ProcessorFactory(
    JsonToTextOptions, ProcessorPluginCapabilities(_JSON, _TEXT), JsonToText
)
TEXT_PREFIX_FACTORY: Final = ProcessorFactory(
    PrefixOptions, ProcessorPluginCapabilities(_TEXT, _TEXT), TextPrefix
)
JSON_COMPACT_FACTORY: Final = ProcessorFactory(
    CompactOptions, ProcessorPluginCapabilities(_JSON, _TEXT), JsonCompact
)
