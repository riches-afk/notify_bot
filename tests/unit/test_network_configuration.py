import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.unit.config_capabilities import (
    registry_with_text_only_client,
    registry_with_text_only_http_source,
)
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.matrix_config_fixture import MATRIX_ENVIRONMENT, NamesOnlyEnvironment, matrix_text
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON

ROOT: Final = Path(__file__).resolve().parents[2]
EMPTY: Final = "schema_version: 1\n"
PROXY_URL: Final = "socks5://127.0.0.1:1080"
PROXY_ENVIRONMENT: Final = {
    "RELAY_PROXY_USER": "private-proxy-username-value",
    "RELAY_PROXY_PASSWORD": "private-proxy-password-value",
}
AUTH: Final = "    username_env: RELAY_PROXY_USER\n    password_env: RELAY_PROXY_PASSWORD\n"
CREDENTIAL_URL: Final = "socks5://private-url-user:private-url-password@127.0.0.1:1080"


def with_proxy(text: str = EMPTY, url: str = PROXY_URL, auth: str = "") -> str:
    return (
        text + "\nnetwork:\n  proxy:\n    enabled: true\n    url: " + json.dumps(url) + "\n" + auth
    )


def custom_binding(group: str, enabled: bool) -> tuple[str, Registry]:
    factory, plugin, options = {
        "sources": (registry_with_text_only_http_source, "text_http",
                    '{url: "https://custom.example/events", external_id_path: id, '
                    'content_path: payload, content_kind: text}'),
        "clients": (registry_with_text_only_client, "text_only", "{}"),
    }[group]
    text = EMPTY + f"{group}:\n  - id: custom\n    plugin: {plugin}\n"
    return text + f"    enabled: {str(enabled).lower()}\n    options: {options}\n", factory()


def check_cli(text: str, environment: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "relay.yaml"
        path.write_text(text, encoding="utf-8")
        parent = {key: value for key, value in os.environ.items()
                  if not key.startswith("RELAY_PROXY_")}
        result = subprocess.run(
            [sys.executable, "-B", "-m", "relay_engine", "config", "check", "-c", str(path)],
            cwd=directory,
            env={**parent, **environment, "PYTHONPATH": os.pathsep.join((
                str(ROOT / "tests/unit/matrix_config_guard"), str(ROOT / "src"),
            ))},
            capture_output=True, text=True, check=False, timeout=10,
        )
        assert sorted(entry.name for entry in Path(directory).iterdir()) == [path.name]
        return result


@pytest.mark.parametrize("url", (PROXY_URL, "socks5://proxy.example.org:1081"))
def test_retains_proxy_when_endpoint_has_no_authentication(url: str) -> None:
    """Given an empty relay and SOCKS5 endpoint; When parsing; Then retain the endpoint."""
    parsed = parse_configuration(with_proxy(url=url), builtin_registry(), {})

    assert parsed.config.model_dump(include={"network": {"proxy": {"url"}}}) == {
        "network": {"proxy": {"url": url}},
    }


def test_checks_names_only_when_proxy_authentication_references_are_paired() -> None:
    """Given names-only ENV and paired auth; When parsing; Then retain refs without value reads."""
    environment = NamesOnlyEnvironment(frozenset(PROXY_ENVIRONMENT))

    parsed = parse_configuration(with_proxy(auth=AUTH), builtin_registry(), environment)

    assert parsed.config.model_dump(include={"network": {"proxy": {
        "username_env", "password_env",
    }}}) == {"network": {"proxy": {
        "username_env": "RELAY_PROXY_USER", "password_env": "RELAY_PROXY_PASSWORD",
    }}}


@pytest.mark.parametrize("field", ("username_env", "password_env"))
def test_rejects_authentication_when_only_one_reference_is_supplied(field: str) -> None:
    """Given an unpaired auth reference; When parsing; Then reject the proxy auth configuration."""
    text = with_proxy(auth=f"    {field}: RELAY_PROXY_USER\n")

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), PROXY_ENVIRONMENT)

    assert "network.proxy" in raised.value.path


@pytest.mark.parametrize("field", ("username_env", "password_env"))
@pytest.mark.parametrize("name", ("", "HAS-DASH", "1INVALID", "HAS SPACE", "${ENV:PROXY_AUTH}"))
def test_rejects_reference_when_proxy_environment_name_is_invalid(field: str, name: str) -> None:
    """Given invalid ENV-name syntax; When parsing paired auth; Then identify the invalid field."""
    original = {"username_env": "RELAY_PROXY_USER", "password_env": "RELAY_PROXY_PASSWORD"}[field]
    text = with_proxy(auth=AUTH.replace(f"{field}: {original}", f"{field}: {json.dumps(name)}"))

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), PROXY_ENVIRONMENT)

    assert raised.value.path.endswith(f"network.proxy.{field}")


@pytest.mark.parametrize("url", (
    CREDENTIAL_URL, "socks5://private-url-user@127.0.0.1:1080",
    "socks5://:private-url-password@127.0.0.1:1080",
    "http://127.0.0.1:1080", "socks4://127.0.0.1:1080", "socks5h://127.0.0.1:1080",
    "socks5://127.0.0.1:1080/", "socks5://127.0.0.1:1080/private-path",
    "socks5://127.0.0.1:1080?password=private-query",
    "socks5://127.0.0.1:1080#private-fragment", "socks5://:1080",
    "socks5://127.0.0.1:0", "socks5://127.0.0.1:-1", "socks5://127.0.0.1:65536",
    "socks5://127.0.0.1:invalid", "socks5://proxy host:1080",
    "socks5://proxy\thost:1080", "socks5://proxy\nhost:1080",
))
def test_rejects_url_safely_when_proxy_endpoint_is_invalid(url: str) -> None:
    """Given an invalid or credential-bearing URL; When parsing; Then report only its field."""
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(with_proxy(url=url), builtin_registry(), {})

    assert raised.value.path.endswith("network.proxy.url")
    assert url not in str(raised.value)
    assert "private-" not in str(raised.value)


@pytest.mark.parametrize(("field", "name"), (
    ("username_env", "RELAY_PROXY_USER"), ("password_env", "RELAY_PROXY_PASSWORD"),
))
def test_reports_missing_name_when_proxy_authentication_environment_is_incomplete(
    field: str, name: str,
) -> None:
    """Given one missing ENV name; When parsing; Then report its name/path without secret values."""
    environment = {key: value for key, value in PROXY_ENVIRONMENT.items() if key != name}

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(with_proxy(auth=AUTH), builtin_registry(), environment)

    assert raised.value.path.endswith(f"network.proxy.{field}")
    assert name in str(raised.value)
    assert all(value not in str(raised.value) for value in PROXY_ENVIRONMENT.values())


@pytest.mark.parametrize(("url", "auth", "environment"), (
    (PROXY_URL, "", {}),
    (PROXY_URL, AUTH, PROXY_ENVIRONMENT),
    ("socks5://rotated-proxy.example:2080", AUTH, PROXY_ENVIRONMENT),
    (PROXY_URL, AUTH.replace("RELAY_PROXY_", "ROTATED_PROXY_"),
     {key.replace("RELAY_PROXY_", "ROTATED_PROXY_"): value
      for key, value in PROXY_ENVIRONMENT.items()}),
    (PROXY_URL, AUTH, {key: "rotated-" + value for key, value in PROXY_ENVIRONMENT.items()}),
))
def test_preserves_snapshot_when_proxy_url_references_or_values_change(
    url: str, auth: str, environment: Mapping[str, str],
) -> None:
    """Given real Matrix routing; When adding/changing proxy inputs; Then keep exact bytes/hash."""
    baseline = parse_configuration(matrix_text(), builtin_registry(), MATRIX_ENVIRONMENT).snapshot

    changed = parse_configuration(
        with_proxy(matrix_text(), url, auth), builtin_registry(),
        {**MATRIX_ENVIRONMENT, **environment},
    ).snapshot

    assert changed == baseline


@pytest.mark.parametrize("source", (
    '{id: feed, plugin: http_json_poll, options: {url: "https://feed.example/events", '
    'external_id_path: id, content_path: payload, content_kind: json}}',
    '{id: feed, plugin: ws_json, options: {url: "wss://feed.example/events", '
    'external_id_path: id, content_path: payload, content_kind: json}}',
    '{id: feed, plugin: polymarket_top10, interval_seconds: 3600, options: {}}',
))
def test_preserves_source_options_when_supported_source_uses_global_proxy(source: str) -> None:
    """Given supported sources; When adding a global proxy; Then need no per-plugin fields."""
    text = EMPTY + "sources:\n  - " + source + "\n"
    baseline = parse_configuration(text, builtin_registry(), {})

    parsed = parse_configuration(with_proxy(text), builtin_registry(), {})

    assert parsed.config.sources == baseline.config.sources


@pytest.mark.parametrize("text", (
    MINIMAL, MINIMAL.split("targets:\n")[0],
    MINIMAL.replace("  - id: route\n", "  - id: route\n    enabled: false\n"),
))
def test_rejects_apprise_when_proxy_is_configured_even_without_active_routes(text: str) -> None:
    """Given enabled Apprise with/without routes; When adding a proxy; Then reject that binding."""
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(with_proxy(text), builtin_registry(), ENVIRONMENT)

    assert raised.value.path == "clients.0.plugin"
    assert PROXY_URL not in str(raised.value)


def test_accepts_proxy_when_apprise_binding_is_disabled() -> None:
    """Given disabled Apprise; When adding a proxy; Then keep the binding disabled, not blocked."""
    text = MINIMAL.replace("    plugin: apprise\n", "    plugin: apprise\n    enabled: false\n")

    parsed = parse_configuration(with_proxy(text), builtin_registry(), ENVIRONMENT)

    assert parsed.config.clients[0].enabled is False


@pytest.mark.parametrize("group", ("sources", "clients"))
def test_rejects_plugin_when_enabled_binding_has_no_proxy_support(group: str) -> None:
    """Given a registered custom plugin; When enabling it with a proxy; Then fail at its binding."""
    text, registry = custom_binding(group, True)
    parse_configuration(text, registry, {})

    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(with_proxy(text), registry, {})

    assert raised.value.path == f"{group}.0.plugin"


@pytest.mark.parametrize("group", ("sources", "clients"))
def test_accepts_plugin_when_unsupported_proxy_binding_is_disabled(group: str) -> None:
    """Given a disabled custom plugin; When adding a proxy; Then retain its existing options."""
    text, registry = custom_binding(group, False)
    baseline = parse_configuration(text, registry, {})

    parsed = parse_configuration(with_proxy(text), registry, {})

    assert parsed.config.model_dump(include={group}) == baseline.config.model_dump(include={group})


@pytest.mark.parametrize("suffix", ("", "network: {}\n"))
def test_preserves_legacy_wire_defaults_when_no_proxy_is_configured(suffix: str) -> None:
    """Given legacy routing without a proxy; When parsing; Then preserve shipped defaults."""
    parsed = parse_configuration(MINIMAL + suffix, builtin_registry(), ENVIRONMENT)

    assert parsed.snapshot.rules_json == PHASE2_RULES_JSON
    assert parsed.snapshot.config_hash == PHASE2_CONFIG_HASH
    assert parsed.config.clients[0].options == {
        "timeout_seconds": 15, "internal_retries": 0, "max_concurrency": 2,
    }


def test_checks_cli_without_io_when_proxy_names_have_unusable_placeholder_values() -> None:
    """Given placeholders and guarded I/O; When checking the real CLI; Then succeed safely."""
    result = check_cli(with_proxy(auth=AUTH), PROXY_ENVIRONMENT)

    assert result.returncode == 0, result.stderr
    assert "configuration valid: sha256=" in result.stdout
    assert result.stderr == ""
    assert all(value not in result.stdout for value in PROXY_ENVIRONMENT.values())


@pytest.mark.parametrize(("text", "environment", "path"), (
    (with_proxy(url=CREDENTIAL_URL), {}, "network.proxy.url"),
    (with_proxy(auth=AUTH), {"RELAY_PROXY_PASSWORD": PROXY_ENVIRONMENT["RELAY_PROXY_PASSWORD"]},
     "network.proxy.username_env"),
    (with_proxy(auth=AUTH), {"RELAY_PROXY_USER": PROXY_ENVIRONMENT["RELAY_PROXY_USER"]},
     "network.proxy.password_env"),
    (with_proxy(MINIMAL), ENVIRONMENT, "clients.0.plugin"),
))
def test_rejects_cli_safely_before_io_when_proxy_configuration_is_invalid(
    text: str, environment: Mapping[str, str], path: str,
) -> None:
    """Given invalid proxy/auth/bindings and guarded I/O; When checking CLI; Then fail safely."""
    result = check_cli(text, environment)

    assert result.returncode == 1, result.stderr
    assert path in result.stderr
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    assert "private-" not in result.stderr
    assert all(value not in result.stderr for value in ENVIRONMENT.values())
