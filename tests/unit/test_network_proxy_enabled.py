import pytest

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.network_proxy import resolve_proxy
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.matrix_config_fixture import MATRIX_ENVIRONMENT, NamesOnlyEnvironment, matrix_text
from tests.unit.test_network_configuration import (
    AUTH,
    CREDENTIAL_URL,
    EMPTY,
    PROXY_ENVIRONMENT,
    PROXY_URL,
    check_cli,
    custom_binding,
)
from tests.unit.test_network_proxy_resolution import UnreadableSecrets


def proxy_text(enabled: bool | None, text: str = EMPTY) -> str:
    flag = "" if enabled is None else f"    enabled: {str(enabled).lower()}\n"
    return text + "\nnetwork:\n  proxy:\n" + flag + f"    url: {PROXY_URL}\n" + AUTH


@pytest.mark.parametrize("enabled", (None, False))
def test_skips_proxy_names_when_proxy_is_omitted_or_disabled(enabled: bool | None) -> None:
    """Given absent auth names/values; When binding disabled proxy; Then parse and resolve None."""
    environment = NamesOnlyEnvironment(frozenset())

    parsed = parse_configuration(proxy_text(enabled), builtin_registry(), environment)
    resolved = resolve_proxy(parsed.config.network.proxy, UnreadableSecrets())

    assert resolved is None


@pytest.mark.parametrize("enabled", (None, False))
def test_skips_proxy_values_when_proxy_is_omitted_or_disabled(enabled: bool | None) -> None:
    """Given an unreadable secret provider; When resolving disabled proxy; Then return None."""
    parsed = parse_configuration(
        proxy_text(enabled), builtin_registry(), NamesOnlyEnvironment(frozenset(PROXY_ENVIRONMENT)),
    )

    resolved = resolve_proxy(parsed.config.network.proxy, UnreadableSecrets())

    assert resolved is None


@pytest.mark.parametrize("enabled", (None, False))
def test_accepts_apprise_when_proxy_is_omitted_or_disabled(enabled: bool | None) -> None:
    """Given active Apprise and no proxy ENV names; When parsing disabled proxy; Then allow it."""
    parsed = parse_configuration(proxy_text(enabled, MINIMAL), builtin_registry(), ENVIRONMENT)

    assert parsed.config.clients[0].plugin == "apprise"
    assert parsed.config.clients[0].enabled is True


@pytest.mark.parametrize("enabled", (None, False))
@pytest.mark.parametrize("group", ("sources", "clients"))
def test_accepts_custom_binding_when_proxy_is_omitted_or_disabled(
    enabled: bool | None, group: str,
) -> None:
    """Given a registered active custom binding; When parsing disabled proxy; Then allow it."""
    text, registry = custom_binding(group, True)
    baseline = parse_configuration(text, registry, {})

    parsed = parse_configuration(proxy_text(enabled, text), registry, {})

    assert parsed.config.model_dump(include={group}) == baseline.config.model_dump(include={group})


@pytest.mark.parametrize("missing", ("RELAY_PROXY_USER", "RELAY_PROXY_PASSWORD"))
def test_requires_proxy_names_when_proxy_is_explicitly_enabled(missing: str) -> None:
    """Given enabled auth and one missing name; When parsing; Then reject its credential field."""
    environment = {key: value for key, value in PROXY_ENVIRONMENT.items() if key != missing}
    field = "username_env" if missing == "RELAY_PROXY_USER" else "password_env"

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(proxy_text(True), builtin_registry(), environment)

    assert raised.value.path == f"network.proxy.{field}"


def test_rejects_apprise_when_proxy_is_explicitly_enabled() -> None:
    """Given enabled proxy and Apprise; When parsing; Then retain the unsupported-binding error."""
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(proxy_text(True, MINIMAL), builtin_registry(), ENVIRONMENT)

    assert raised.value.path == "clients.0.plugin"


@pytest.mark.parametrize("enabled", (None, False))
@pytest.mark.parametrize(("fields", "path"), (
    (AUTH, "config.network.proxy.url"),
    ("    url: http://127.0.0.1:1080\n" + AUTH, "config.network.proxy.url"),
    (f"    url: {CREDENTIAL_URL}\n" + AUTH, "config.network.proxy.url"),
    (f"    url: {PROXY_URL}\n    username_env: RELAY_PROXY_USER\n", "config.network.proxy"),
    (f"    url: {PROXY_URL}\n    password_env: RELAY_PROXY_PASSWORD\n", "config.network.proxy"),
    (f"    url: {PROXY_URL}\n" + AUTH.replace("RELAY_PROXY_USER", "INVALID-NAME"),
     "config.network.proxy.username_env"),
))
def test_rejects_invalid_format_when_proxy_is_omitted_or_disabled(
    enabled: bool | None, fields: str, path: str,
) -> None:
    """Given disabled proxy with invalid URL/auth schema; When parsing; Then still reject safely."""
    flag = "" if enabled is None else "    enabled: false\n"
    text = EMPTY + "network:\n  proxy:\n" + flag + fields

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), {})

    assert raised.value.path == path
    assert "private-" not in str(raised.value)


@pytest.mark.parametrize("enabled", (None, False, True))
def test_preserves_snapshot_when_proxy_enabled_flag_changes(enabled: bool | None) -> None:
    """Given a real route; When changing only proxy policy; Then keep routing bytes and hash."""
    text = matrix_text()
    baseline = parse_configuration(text, builtin_registry(), MATRIX_ENVIRONMENT).snapshot

    parsed = parse_configuration(
        proxy_text(enabled, text), builtin_registry(), {**MATRIX_ENVIRONMENT, **PROXY_ENVIRONMENT},
    )

    assert parsed.snapshot.rules_json.encode("utf-8") == baseline.rules_json.encode("utf-8")
    assert parsed.snapshot.config_hash == baseline.config_hash


@pytest.mark.parametrize("enabled", (None, False))
def test_checks_cli_when_proxy_authentication_is_disabled_without_environment(
    enabled: bool | None,
) -> None:
    """Given disabled proxy with guarded I/O and absent auth; When CLI checks; Then succeed."""
    result = check_cli(proxy_text(enabled, MINIMAL), ENVIRONMENT)

    assert result.returncode == 0, result.stderr
    assert "configuration valid: sha256=" in result.stdout
    assert result.stderr == ""
