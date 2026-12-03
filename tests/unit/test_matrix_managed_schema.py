import json
from pathlib import Path

import pytest
from pydantic import JsonValue, ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.config_schema import ClientConfig, RelayConfig
from relay_engine.infrastructure.yaml_loader import load_yaml


@pytest.mark.parametrize(("section", "expected"), [
    ({}, "runtime/matrix"), ({"base_path": "managed/identities"}, "managed/identities"),
])
def test_preserves_matrix_root_when_defaults_or_explicit_path_are_configured(
    section: dict[str, JsonValue], expected: str,
) -> None:
    # Given an explicit root and a managed client without manual storage options.
    raw = {"schema_version": 1, "matrix": section,
           "clients": [{"id": "0", "plugin": "matrix_e2ee"}]}

    # When the root schema parses the managed configuration.
    config = RelayConfig.model_validate(raw)

    # Then both Python and JSON serialization retain the effective root setting.
    assert config.matrix is not None
    assert config.matrix.base_path == expected
    assert config.model_dump()["matrix"] == {"base_path": expected}
    assert json.loads(config.model_dump_json())["matrix"] == {"base_path": expected}


@pytest.mark.parametrize("section", [{}, {"matrix": None}])
def test_omits_matrix_when_non_matrix_configuration_has_no_root(
    section: dict[str, JsonValue],
) -> None:
    # Given an existing plugin ID and no effective Matrix root.
    raw = {"schema_version": 1, "clients": [{"id": "notices", "plugin": "apprise"}],
           **section}

    # When parsing and serializing the non-Matrix configuration.
    config = RelayConfig.model_validate(raw)

    # Then neither optional service appears and the unrelated ID is unchanged.
    assert config.clients[0].id == "notices"
    assert "matrix" not in config.model_dump()
    assert "matrix" not in json.loads(config.model_dump_json())
    assert "llm" not in config.model_dump()


@pytest.mark.parametrize("section", [{}, {"matrix": None}])
@pytest.mark.parametrize("enabled", [True, False])
def test_requires_matrix_root_when_managed_client_is_declared(
    section: dict[str, JsonValue], enabled: bool,
) -> None:
    # Given a managed client, including one disabled for this run, without a root.
    raw: dict[str, JsonValue] = {"schema_version": 1, "clients": [
        {"id": "0", "plugin": "matrix_e2ee", "enabled": enabled},
    ], **section}

    # When the root configuration is validated.
    with pytest.raises(ValidationError, match="matrix root configuration is required"):
        RelayConfig.model_validate(raw)

    # Then declaring a managed identity cannot silently select an implicit root.


@pytest.mark.parametrize("section", [True, 1, "managed/matrix", []])
def test_rejects_matrix_root_when_section_is_not_a_mapping(section: JsonValue) -> None:
    # Given a present root with an invalid structural type.
    raw = {"schema_version": 1, "matrix": section}

    # When the root schema parses it.
    with pytest.raises(ValidationError) as raised:
        RelayConfig.model_validate(raw)

    # Then the structural error belongs to the Matrix section.
    assert raised.value.errors(include_input=False)[0]["loc"] == ("matrix",)


@pytest.mark.parametrize("value", [
    "", " \t\n", "private\x00path", None, 1, True, [], {},
    "https://example.invalid/matrix", "//remote/matrix", "\\\\remote\\matrix",
])
def test_rejects_base_path_when_not_a_nonblank_local_string(value: JsonValue) -> None:
    # Given one malformed root storage setting.
    raw = {"schema_version": 1, "matrix": {"base_path": value}}

    # When the root schema validates it without inspecting the filesystem.
    with pytest.raises(ValidationError) as raised:
        RelayConfig.model_validate(raw)

    # Then the specific path field fails rather than coercing an invalid value.
    assert raised.value.errors(include_input=False)[0]["loc"] == ("matrix", "base_path")


@pytest.mark.parametrize("field", ["credential_file", "crypto_store_path", "unknown"])
def test_rejects_matrix_field_when_root_setting_is_unknown(field: str) -> None:
    # Given a manual identity path or another unsupported root setting.
    raw = {"schema_version": 1, "matrix": {field: "manual/path"}}

    # When validating the strict root contract.
    with pytest.raises(ValidationError) as raised:
        RelayConfig.model_validate(raw)

    # Then unknown root fields are not ignored.
    error = raised.value.errors(include_input=False)[0]
    assert (error["loc"], error["type"]) == (("matrix", field), "extra_forbidden")


@pytest.mark.parametrize("identifier", ["0", "1", "9223372036854775808", "18446744073709551615"])
def test_retains_client_id_when_yaml_string_is_canonical_uint64(identifier: str) -> None:
    # Given quoted decimal IDs at zero, ordinary values, and both uint64 upper halves.
    raw = load_yaml(f"id: '{identifier}'\nplugin: matrix_e2ee\n")

    # When validating the public client schema.
    client = ClientConfig.model_validate(raw)

    # Then the exact decimal string survives without integer conversion.
    assert client.id == identifier
    assert client.model_dump()["id"] == identifier


@pytest.mark.parametrize("identifier", ["00", "01", "-1", "notices", "18446744073709551616"])
def test_rejects_client_id_when_managed_decimal_is_noncanonical(identifier: str) -> None:
    # Given values allowed by the generic plugin ID alphabet but not the managed policy.
    raw = {"id": identifier, "plugin": "matrix_e2ee"}

    # When the public client boundary validates the managed ID.
    with pytest.raises(ValidationError, match="canonical uint64 decimal string"):
        ClientConfig.model_validate(raw)

    # Then the managed policy is applied in addition to generic string validation.


@pytest.mark.parametrize("identifier", ["0", "1", "18446744073709551615"])
def test_rejects_client_id_when_yaml_decimal_is_unquoted(identifier: str) -> None:
    # Given a YAML integer instead of a quoted decimal string.
    raw = load_yaml(f"id: {identifier}\nplugin: matrix_e2ee\n")

    # When existing strict string validation handles the input.
    with pytest.raises(ValidationError) as raised:
        ClientConfig.model_validate(raw)

    # Then the integer is rejected before the managed string policy runs.
    error = raised.value.errors(include_input=False)[0]
    assert (error["loc"], error["type"]) == (("id",), "string_type")


@pytest.mark.parametrize("plugin", ["apprise", "custom"])
@pytest.mark.parametrize("identifier", ["notices_2-primary", "001", "-1", "18446744073709551616"])
def test_preserves_other_plugin_id_when_managed_policy_does_not_apply(
    plugin: str, identifier: str,
) -> None:
    # Given an existing generic plugin ID and plugin-owned options.
    raw = {"id": identifier, "plugin": plugin, "options": {"crypto_store_path": "plugin/path"}}

    # When the shared client schema parses that plugin.
    client = ClientConfig.model_validate(raw)

    # Then neither ID restrictions nor managed option rejection leak into other plugins.
    assert client.id == identifier
    assert client.options == {"crypto_store_path": "plugin/path"}


def test_rejects_credential_file_when_manual_client_path_is_supplied() -> None:
    # Given an otherwise valid managed client with a top-level credential override.
    raw = {"id": "0", "plugin": "matrix_e2ee", "credential_file": "manual/credentials.json"}

    # When the existing strict client boundary parses it.
    with pytest.raises(ValidationError) as raised:
        ClientConfig.model_validate(raw)

    # Then manual credential paths remain forbidden.
    error = raised.value.errors(include_input=False)[0]
    assert (error["loc"], error["type"]) == (("credential_file",), "extra_forbidden")


@pytest.mark.parametrize("value", ["manual/crypto", "", None])
def test_rejects_crypto_override_when_managed_option_key_is_present(value: JsonValue) -> None:
    # Given an explicit override, including empty and null values.
    raw = {"id": "0", "plugin": "matrix_e2ee", "options": {"crypto_store_path": value}}

    # When validating the external client configuration.
    with pytest.raises(ValidationError, match="crypto_store_path"):
        ClientConfig.model_validate(raw)

    # Then only the managed layout can choose the effective crypto store.


@pytest.mark.parametrize("identifier", [
    "", "00", "01", "-1", "+1", " 1", "1 ", "1\n", "1.0", "1e3", "1_0", "0x1",
    "\u0661", "\uff11", "../1", "1/2", "18446744073709551616",
    pytest.param("9" * 5000, id="oversized-decimal"),
])
def test_rejects_domain_id_when_decimal_syntax_or_uint64_range_is_invalid(identifier: str) -> None:
    from relay_engine.domain.matrix_storage import parse_matrix_client_id

    # Given a noncanonical path component or an integer outside uint64.
    # When the shared domain boundary parses the identifier.
    with pytest.raises(ValueConstraintError, match="canonical uint64 decimal string"):
        parse_matrix_client_id(identifier)

    # Then future CLI and storage consumers share the same strict rejection policy.


@pytest.mark.parametrize("identifier", ["0", "18446744073709551615"])
@pytest.mark.parametrize("absolute", [False, True])
def test_derives_identity_paths_when_base_is_relative_or_absolute(
    tmp_path: Path, identifier: str, absolute: bool,
) -> None:
    from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id

    # Given a lexical storage root and a parsed ID, without any existing identity files.
    base = tmp_path / "missing-matrix" if absolute else Path("missing-matrix")
    layout = MatrixStorageLayout(base_path=base)
    client_id = parse_matrix_client_id(identifier)

    # When deriving the two managed paths.
    credential = layout.credential_path(client_id)
    crypto = layout.crypto_store_path(client_id)

    # Then relative roots stay relative to cwd and absolute roots retain their prefix.
    assert credential == base / "credential" / f"{identifier}.json"
    assert crypto == base / "crypto" / identifier
    assert credential.is_absolute() == absolute
    assert crypto.is_absolute() == absolute


def test_parses_without_storage_io_when_matrix_root_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a missing relative root under an isolated working directory.
    monkeypatch.chdir(tmp_path)
    raw = load_yaml("schema_version: 1\nmatrix: {base_path: missing/matrix}\n"
                    "clients: [{id: '0', plugin: matrix_e2ee}]\n")

    # When parsing a root that has no directory, credential file, or crypto store.
    config = RelayConfig.model_validate(raw)

    # Then parsing neither requires nor creates the managed storage tree.
    assert config.matrix is not None
    assert config.matrix.base_path == "missing/matrix"
    assert list(tmp_path.iterdir()) == []
