from dataclasses import dataclass, field

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.source import PollingSource
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import MAX_BATCH_EVENTS, MAX_EVENT_BYTES
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from relay_engine.infrastructure.source_credentials import is_secret_header
from relay_engine.sources.http_json_poll import HttpJsonPollSource


@dataclass(frozen=True, slots=True)
class HttpJsonPollFactory:
    secrets: SecretProvider
    timeout_seconds: float = 15
    max_event_bytes: int = MAX_EVENT_BYTES
    max_batch_events: int = MAX_BATCH_EVENTS
    max_decoded_response_bytes: int = 33_554_432
    options_schema: type[HttpOptions] = HttpOptions
    api_version: int = 1
    distribution_version: str = "0.1.0"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text", "json"}))
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    def execution_settings(self, config: HttpOptions) -> HttpExecutionSettings:
        if (config.cursor_query_param is not None
                and config.cursor_query_param in config.query_params):
            raise ConfigurationError("sources.options.query_params", "cursor parameter conflicts")
        literal_headers = []
        secret_headers = []
        for header, value in config.headers.items():
            if is_secret_header(header):
                secret_headers.append((header, value[len("${ENV:"):-1]))
            else:
                literal_headers.append((header, value))
        return HttpExecutionSettings(
            url=config.url, content_path=config.content_path, content_kind=config.content_kind,
            literal_headers=tuple(literal_headers), secret_headers=tuple(secret_headers),
            query_params=tuple(config.query_params.items()), items_path=config.items_path,
            external_id_path=config.external_id_path, occurred_at_path=config.occurred_at_path,
            cursor_query_param=config.cursor_query_param,
            next_checkpoint_path=config.next_checkpoint_path, timeout_seconds=self.timeout_seconds,
            max_event_bytes=self.max_event_bytes, max_batch_events=self.max_batch_events,
            max_decoded_response_bytes=self.max_decoded_response_bytes,
            proxy=self.proxy,
        )

    def create(self, config: HttpOptions) -> PollingSource:
        return HttpJsonPollSource(self.execution_settings(config), self.secrets)
