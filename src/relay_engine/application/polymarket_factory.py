from dataclasses import dataclass

from relay_engine.contracts.plugins import SourcePluginCapabilities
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

    def create(self, config: PolymarketTop10Options) -> PolymarketTop10Source:
        return PolymarketTop10Source(self.settings)
