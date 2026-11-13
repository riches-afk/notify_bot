from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config_schema import ProxyConfig, RelayConfig
from relay_engine.infrastructure.proxy_endpoint import parse_proxy_endpoint
from relay_engine.infrastructure.secrets import SecretResolver


def validate_proxy_bindings(config: RelayConfig) -> None:
    if config.network.proxy is None or not config.network.proxy.enabled:
        return
    for index, source in enumerate(config.sources):
        if source.enabled and source.plugin not in {
            "http_json_poll", "polymarket_top10", "ws_json",
        }:
            raise ConfigurationError(
                f"sources.{index}.plugin", "source plugin does not support the configured proxy",
            )
    for index, client in enumerate(config.clients):
        if client.enabled and client.plugin != "matrix_e2ee":
            raise ConfigurationError(
                f"clients.{index}.plugin", "client plugin does not support the configured proxy",
            )


def require_proxy_secret_references(proxy: ProxyConfig | None, resolver: SecretResolver) -> None:
    if proxy is None or not proxy.enabled:
        return
    for field, name in (("username_env", proxy.username_env), ("password_env", proxy.password_env)):
        if name is not None:
            path = f"network.proxy.{field}"
            resolver.require(resolver.reference(f"${{ENV:{name}}}", path), path)


def resolve_proxy(proxy: ProxyConfig | None, secrets: SecretProvider) -> Socks5Proxy | None:
    if proxy is None or not proxy.enabled:
        return None
    endpoint = parse_proxy_endpoint(proxy.url)
    if proxy.username_env is None or proxy.password_env is None:
        return endpoint
    username = _credential(secrets, proxy.username_env, "username_env")
    password = _credential(secrets, proxy.password_env, "password_env")
    return Socks5Proxy(endpoint.host, endpoint.port, (username, password))


def _credential(secrets: SecretProvider, name: str, field: str) -> str:
    path = f"network.proxy.{field}"
    try:
        value = secrets.get(name)
    except ConfigurationError:
        raise ConfigurationError(path, "proxy credential is unavailable") from None
    if not value or not value.isascii() or len(value) > 255:
        raise ConfigurationError(path, "proxy credential must contain 1 to 255 ASCII bytes")
    return value
