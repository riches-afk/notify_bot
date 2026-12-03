from collections.abc import Callable
from dataclasses import dataclass, field, replace

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.polling import PollingReport, PollingReporter
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source


@dataclass(frozen=True, slots=True)
class PolymarketTop10Factory:
    settings: PolymarketSettings = PolymarketSettings()
    options_schema: type[PolymarketTop10Options] = PolymarketTop10Options
    api_version: int = 1
    distribution_version: str = "0.1.0"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))
    on_parse_fallback: Callable[[int], None] | None = field(default=None, kw_only=True)

    def create(self, config: PolymarketTop10Options) -> PolymarketTop10Source:
        return PolymarketTop10Source(
            replace(self.settings, debug=config.debug, top_n=config.top_n,
                    event_budget_bytes=config.event_budget_bytes),
            on_parse_fallback=self.on_parse_fallback,
            exclude_tag_ids=frozenset(config.exclude_tag_ids),
        )


def report_parse_fallback(
    reporter: PollingReporter, source_id: str, parent_ordinal: int,
) -> None:
    reporter.emit(PollingReport(source_id, "parent_parse_fallback", parent_ordinal=parent_ordinal))
