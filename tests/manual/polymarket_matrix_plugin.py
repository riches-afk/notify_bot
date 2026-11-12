import os
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.manual.phase7_acceptance_origins import register_origin_receipt


class LoopbackPolymarketOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    endpoint: str


@dataclass(frozen=True, slots=True)
class LoopbackPolymarketFactory:
    environment: Mapping[str, str] = field(default_factory=lambda: os.environ)
    options_schema: type[LoopbackPolymarketOptions] = LoopbackPolymarketOptions
    api_version: int = 1
    distribution_version: str = "0.0.0"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))

    def create(self, config: LoopbackPolymarketOptions) -> PolymarketTop10Source:
        endpoint = urlsplit(config.endpoint)
        if endpoint.hostname != "127.0.0.1" or endpoint.scheme != "https":
            raise ConfigurationError("loopback_polymarket.endpoint", "verified loopback required")
        context = ssl.create_default_context(cafile=self.environment["LOOPBACK_HTTP_CA"])

        def client() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                verify=context, trust_env=False, follow_redirects=False, timeout=4,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )

        source = PolymarketTop10Source(
            PolymarketSettings(timeout_seconds=4), endpoint=config.endpoint, client_factory=client,
        )
        register_origin_receipt(self.environment)
        return source


factory = LoopbackPolymarketFactory()
