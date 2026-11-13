from collections.abc import Callable
from dataclasses import dataclass, field

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.source import StreamingSource
from relay_engine.domain.models import MAX_EVENT_BYTES
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from relay_engine.infrastructure.source_credentials import is_secret_header
from relay_engine.sources.ws_json import WsJsonSource


@dataclass(frozen=True, slots=True)
class WsJsonFactory:
    secrets: SecretProvider
    on_rejected: Callable[[FrameRejectionReason], None]
    max_event_bytes: int = MAX_EVENT_BYTES
    max_message_bytes: int = 1_048_576
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    @property
    def api_version(self) -> int:
        return 1

    @property
    def distribution_version(self) -> str:
        return "0.1.0"

    @property
    def options_schema(self) -> type[WebSocketOptions]:
        return WebSocketOptions

    @property
    def capabilities(self) -> SourcePluginCapabilities:
        return SourcePluginCapabilities(frozenset({"text", "json"}))

    def execution_settings(self, config: WebSocketOptions) -> WebSocketExecutionSettings:
        literal_headers = []
        secret_headers = []
        for header, value in config.headers.items():
            if is_secret_header(header):
                secret_headers.append((header, value[len("${ENV:"):-1]))
            else:
                literal_headers.append((header, value))
        return WebSocketExecutionSettings(
            url=config.url, content_path=config.content_path, content_kind=config.content_kind,
            literal_headers=tuple(literal_headers), secret_headers=tuple(secret_headers),
            subprotocols=config.subprotocols, subscription_json=config.subscription_json,
            external_id_path=config.external_id_path,
            connect_timeout_seconds=config.connect_timeout_seconds,
            heartbeat_seconds=config.heartbeat_seconds,
            reconnect_max_seconds=config.reconnect_max_seconds,
            max_event_bytes=self.max_event_bytes, max_message_bytes=self.max_message_bytes,
            proxy=self.proxy,
        )

    def create(self, config: WebSocketOptions) -> StreamingSource:
        return WsJsonSource(self.execution_settings(config), self.secrets,
                            on_rejected=self.on_rejected)
