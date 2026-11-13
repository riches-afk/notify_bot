from dataclasses import replace
from typing import Final

import pytest
from pydantic import ValidationError

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import ProxyConfig
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from tests.unit.matrix_config_fixture import NamesOnlyEnvironment
from tests.unit.test_network_configuration import AUTH, EMPTY, PROXY_ENVIRONMENT, with_proxy

ENDPOINT: Final = "socks5://proxy-canary.invalid:1080"


class UnreadableSecrets:
    def get(self, name: str) -> str:
        raise AssertionError("this path must not read secret values")


def resolve(
    endpoint: str | None, secrets: SecretProvider, authenticated: bool = True,
) -> Socks5Proxy | None:
    auth = AUTH if authenticated else ""
    text = EMPTY if endpoint is None else with_proxy(url=endpoint, auth=auth)
    parsed = parse_configuration(text, builtin_registry(), NamesOnlyEnvironment(
        frozenset(PROXY_ENVIRONMENT),
    ))
    proxy = parsed.config.network.proxy
    return resolve_proxy(proxy, secrets)


@pytest.mark.parametrize("settings", (
    HttpExecutionSettings("https://source.invalid/events", "payload", "json"),
    WebSocketExecutionSettings("wss://source.invalid/events", "payload", "json"),
    PolymarketSettings(),
))
def test_carries_proxy_privately_when_execution_settings_receive_resolved_value(
    settings: HttpExecutionSettings | WebSocketExecutionSettings | PolymarketSettings,
) -> None:
    """Given resolved credentials; When attaching execution policy; Then carry it privately."""
    proxy = Socks5Proxy("proxy-canary.invalid", 1080, ("user-canary", "password-canary"))

    configured = replace(settings, proxy=proxy)

    assert settings.proxy is None
    assert configured.proxy is proxy
    assert "canary" not in repr(configured)
    assert "canary" not in repr(proxy)


@pytest.mark.parametrize("endpoint", (None, ENDPOINT))
def test_avoids_secret_reads_when_proxy_or_authentication_is_absent(endpoint: str | None) -> None:
    """Given a missing proxy/auth pair; When resolving; Then never access the secret provider."""
    result = resolve(endpoint, UnreadableSecrets(), authenticated=False)

    expected = None if endpoint is None else Socks5Proxy("proxy-canary.invalid", 1080)
    assert result == expected


def test_preserves_reserved_ascii_when_runtime_credentials_are_resolved() -> None:
    """Given reserved ASCII credentials; When resolving; Then preserve both values exactly."""
    username = "user-canary:@/?#%[]\\ !+$&'()*+,;=\t\x00"
    password = "password-canary%40:@/?#[]\\ !~\x7f"
    secrets = SecretResolver({"RELAY_PROXY_USER": username, "RELAY_PROXY_PASSWORD": password})

    result = resolve(ENDPOINT, secrets)

    assert result == Socks5Proxy("proxy-canary.invalid", 1080, (username, password))
    assert "canary" not in repr(result)


@pytest.mark.parametrize("field", ("username_env", "password_env"))
@pytest.mark.parametrize("value", ("", "credential-canary-\u00e9", "credential-canary" + "x" * 239))
def test_rejects_credentials_safely_when_runtime_value_is_outside_socks5_limits(
    field: str, value: str,
) -> None:
    """Given empty/non-ASCII/256-byte auth; When resolving; Then report its safe field only."""
    name = {"username_env": "RELAY_PROXY_USER", "password_env": "RELAY_PROXY_PASSWORD"}[field]
    environment = {**PROXY_ENVIRONMENT, name: value}

    with pytest.raises(ConfigurationError) as raised:
        resolve(ENDPOINT, SecretResolver(environment))

    assert raised.value.path == f"network.proxy.{field}"
    assert "canary" not in str(raised.value)
    assert "canary" not in repr(raised.value)
    assert all(secret not in str(raised.value) for secret in PROXY_ENVIRONMENT.values())


def test_accepts_credentials_when_both_values_have_255_ascii_bytes() -> None:
    """Given the SOCKS5 auth length boundary; When resolving; Then preserve both 255-byte values."""
    username, password = "u" * 255, "p" * 255

    result = resolve(ENDPOINT, SecretResolver({
        "RELAY_PROXY_USER": username, "RELAY_PROXY_PASSWORD": password,
    }))

    assert result == Socks5Proxy("proxy-canary.invalid", 1080, (username, password))


@pytest.mark.parametrize(("field", "missing"), (
    ("username_env", "RELAY_PROXY_USER"), ("password_env", "RELAY_PROXY_PASSWORD"),
))
def test_reports_credential_field_when_runtime_environment_loses_required_name(
    field: str, missing: str,
) -> None:
    """Given a name lost after cold check; When resolving at runtime; Then fail safely."""
    environment = {key: value for key, value in PROXY_ENVIRONMENT.items() if key != missing}

    with pytest.raises(ConfigurationError) as raised:
        resolve(ENDPOINT, SecretResolver(environment))

    assert raised.value.path == f"network.proxy.{field}"
    assert all(value not in repr(raised.value) for value in PROXY_ENVIRONMENT.values())


@pytest.mark.parametrize(("endpoint", "host", "port"), (
    ("socks5://[::1]:1080", "::1", 1080),
    ("socks5://[2001:db8::1]:65535", "2001:db8::1", 65535),
    ("socks5://proxy-canary.invalid:1", "proxy-canary.invalid", 1),
))
def test_resolves_endpoint_when_ipv6_brackets_or_explicit_port_boundaries_are_used(
    endpoint: str, host: str, port: int,
) -> None:
    """Given bracketed IPv6 or boundary ports; When resolving; Then expose host/port without DNS."""
    result = resolve(endpoint, UnreadableSecrets(), authenticated=False)

    assert result == Socks5Proxy(host, port)


@pytest.mark.parametrize("endpoint", (
    "socks5://proxy-canary.invalid", "socks5://proxy-canary.invalid:",
    "socks5://@proxy-canary.invalid:1080", "socks5://[::1]suffix:1080",
    "socks5://::1:1080", "socks5://[invalid]:1080",
    "socks5://proxy-canary.invalid:1080?", "socks5://proxy-canary.invalid:1080#",
    "socks5://proxy-canary.invalid\\:1080", "socks5://proxy-canary.invalid\x00:1080",
    "socks5://proxy-canary.invalid\x7f:1080", "socks5://${ENV:PROXY_HOST}:1080",
))
def test_rejects_endpoint_safely_when_authority_or_delimiters_are_malformed(endpoint: str) -> None:
    """Given malformed proxy syntax; When parsing; Then reject its URL without echoing input."""
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(with_proxy(url=endpoint), builtin_registry(), {})

    assert raised.value.path.endswith("network.proxy.url")
    assert "canary" not in str(raised.value)
    assert "canary" not in repr(raised.value)


def test_hides_endpoint_when_validated_configuration_is_represented() -> None:
    """Given an endpoint canary; When representing parsed configuration; Then omit the endpoint."""
    parsed = parse_configuration(with_proxy(url=ENDPOINT), builtin_registry(), {})

    represented = repr(parsed)

    assert "canary" not in represented


def test_hides_input_when_proxy_model_reports_invalid_endpoint() -> None:
    """Given a credential-bearing endpoint; When validating its model; Then hide input in errors."""
    with pytest.raises(ValidationError) as raised:
        ProxyConfig(url="socks5://user-canary:password-canary@proxy-canary.invalid:1080")

    assert "canary" not in str(raised.value)
    assert "canary" not in repr(raised.value)
