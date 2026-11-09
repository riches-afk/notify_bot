import os
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.manual.phase7_acceptance_origins import register_origin_receipt


@dataclass(frozen=True, slots=True)
class LoopbackHttpFactory:
    environment: Mapping[str, str] = field(default_factory=lambda: os.environ)
    options_schema: type[HttpOptions] = HttpOptions
    api_version: int = 1
    distribution_version: str = "0.0.0"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: HttpOptions) -> HttpJsonPollSource:
        if urlsplit(config.url).hostname not in {"127.0.0.1", "localhost"}:
            raise ConfigurationError("loopback_http.url", "test fixture requires a loopback host")
        ca_file = self.environment.get("LOOPBACK_HTTP_CA")
        if not ca_file:
            raise ConfigurationError(
                "loopback_http.ca", "LOOPBACK_HTTP_CA is required for creation",
            )
        context = ssl.create_default_context(cafile=ca_file)
        factory = HttpJsonPollFactory(SecretResolver(self.environment), timeout_seconds=2)

        def client() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                verify=context, trust_env=False, follow_redirects=False, timeout=2,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )

        source = HttpJsonPollSource(
            factory.execution_settings(config), factory.secrets, client_factory=client,
        )
        register_origin_receipt(self.environment)
        return source


factory = LoopbackHttpFactory()
