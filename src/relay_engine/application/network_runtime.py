from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.network_proxy import resolve_proxy, validate_proxy_bindings
from relay_engine.infrastructure.registry import Registry


def preflight_network(
    config: RelayConfig, *, secrets: SecretProvider, registry: Registry | None = None,
) -> Socks5Proxy | None:
    validate_proxy_bindings(config)
    if config.network.proxy is None or not config.network.proxy.enabled:
        return None
    if registry is not None:
        raise ConfigurationError("network.proxy", "supplied registry cannot enforce global proxy")
    return resolve_proxy(config.network.proxy, secrets)
