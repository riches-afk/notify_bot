from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from pydantic import JsonValue, ValidationError

from relay_engine.domain.llm import LlmError, LlmErrorCode, LlmReply, LlmUsage
from relay_engine.infrastructure import llm_schema
from tests.unit.llm_config_fixture import NODE


def test_uses_public_defaults_when_only_required_node_fields_are_supplied() -> None:
    # Given the minimum configured endpoint, environment name and model.
    values = dict(NODE)

    # When parsing a node without optional execution or generation settings.
    node = llm_schema.LlmNodeConfig.model_validate(values)

    # Then the published execution defaults apply and generation options stay unset.
    assert (node.timeout_seconds, node.request_timeout_seconds, node.max_concurrency) == (60, 20, 4)
    assert node.max_retries == 2
    assert node.token_limit_parameter == "max_completion_tokens"
    assert node.max_output_tokens is None
    assert node.temperature is None


@pytest.mark.parametrize(("field", "value"), [
    (field, value)
    for field in ("timeout_seconds", "request_timeout_seconds")
    for value in (True, False, "1", 0, -1, float("nan"), float("inf"), -float("inf"))
] + [
    (field, value)
    for field in ("max_concurrency", "max_output_tokens")
    for value in (True, False, "2", 0, -1, 1.0, 1.5)
] + [("max_retries", value) for value in (True, False, "0", -1, 0.0, 1.5)] + [
    ("temperature", value)
    for value in (True, False, "0", float("nan"), float("inf"), -float("inf"))
])
def test_rejects_numeric_input_when_boolean_coercive_nonfinite_or_out_of_bounds(
    field: str, value: JsonValue,
) -> None:
    # Given exactly one invalid numeric field on an otherwise valid node.
    values = {**NODE, field: value}

    # When schema validation handles the field.
    with pytest.raises(ValidationError) as raised:
        llm_schema.LlmNodeConfig.model_validate(values)

    # Then failure belongs to that field, rather than another invalid fixture input.
    assert raised.value.errors(include_input=False)[0]["loc"] == (field,)


@pytest.mark.parametrize(("field", "value"), [
    ("timeout_seconds", 0.125), ("request_timeout_seconds", 1),
    ("max_concurrency", 1), ("max_retries", 0), ("max_output_tokens", 1),
    ("temperature", 0), ("temperature", -12.5), ("temperature", 100),
    ("temperature", None), ("max_output_tokens", None),
    ("token_limit_parameter", "max_tokens"),
])
def test_preserves_setting_when_numeric_boundary_or_supported_option_is_explicit(
    field: str, value: JsonValue,
) -> None:
    # Given explicit zero, a valid boundary, null, or the alternate token parameter.
    values = {**NODE, field: value}

    # When parsing the caller's generation and execution settings.
    node = llm_schema.LlmNodeConfig.model_validate(values)

    # Then no truthiness default or invented temperature range replaces the setting.
    assert node.model_dump()[field] == value


@pytest.mark.parametrize("url", [
    "http://llm.example.org/v1", "wss://llm.example.org/v1", "https:///v1",
    "https://:443/v1", "https://user:private@llm.example.org/v1",
    "https://llm.example.org/v1?api_key=private", "https://llm.example.org/v1#private",
    "https://llm.example.org:65536/v1", "https://llm.example.org:invalid/v1",
    "https://llm.example.org/v1\n", "https://llm.example.org/\tv1",
    "https://llm.example.org/\x00v1", "https://llm.example.org/\x7fv1",
    "https://${ENV:LLM_HOST}/v1",
])
def test_rejects_base_url_when_endpoint_is_insecure_ambiguous_or_interpolated(url: str) -> None:
    # Given a malformed HTTPS root or a credential/control/interpolation component.
    values = {**NODE, "base_url": url}

    # When the endpoint boundary parses the node.
    with pytest.raises(ValidationError) as raised:
        llm_schema.LlmNodeConfig.model_validate(values)

    # Then the endpoint itself is rejected.
    assert raised.value.errors(include_input=False)[0]["loc"] == ("base_url",)


@pytest.mark.parametrize("url", [
    "https://llm.example.org/prefix/v1", "https://llm.example.org:8443/prefix/v1/",
    "https://[::1]:8443/prefix/v1",
])
def test_preserves_api_root_when_https_endpoint_has_prefix_and_valid_port(url: str) -> None:
    # Given a valid root that the SDK must later extend without losing its prefix.
    values = {**NODE, "base_url": url}

    # When the shared schema parses the node.
    node = llm_schema.LlmNodeConfig.model_validate(values)

    # Then the supplied API root remains intact.
    assert node.base_url == url


@pytest.mark.parametrize(("field", "value"), [
    ("model", ""), ("model", " \t\n"), ("model", "private\ud800"),
    ("model", "private\udfff"), ("model", "${ENV:MODEL}"),
    ("model", "prefix-${MODEL}"), ("model", None), ("model", 123),
    ("api_key_env", ""), ("api_key_env", "1KEY"), ("api_key_env", " KEY "),
    ("api_key_env", "KEY-NAME"), ("api_key_env", "KEY\n"),
    ("api_key_env", "${ENV:KEY}"), ("api_key_env", "file:private"),
    ("api_key_env", "sk-private-literal"), ("api_key_env", "\u00e9KEY"),
    ("token_limit_parameter", "max_tokens_and_completion_tokens"),
])
def test_rejects_node_setting_when_model_env_name_or_token_selector_is_invalid(
    field: str, value: JsonValue,
) -> None:
    # Given one malformed public string setting.
    values = {**NODE, field: value}

    # When validating the typed node.
    with pytest.raises(ValidationError) as raised:
        llm_schema.LlmNodeConfig.model_validate(values)

    # Then validation identifies the offending field.
    assert raised.value.errors(include_input=False)[0]["loc"] == (field,)


@pytest.mark.parametrize("field", ["base_url", "api_key_env", "model"])
def test_requires_node_field_when_required_setting_is_absent(field: str) -> None:
    # Given an otherwise valid node without one required setting.
    values = {name: value for name, value in NODE.items() if name != field}

    # When validating that node.
    with pytest.raises(ValidationError) as raised:
        llm_schema.LlmNodeConfig.model_validate(values)

    # Then no ambient or implicit default supplies it.
    assert raised.value.errors(include_input=False)[0]["loc"] == (field,)


@pytest.mark.parametrize("field", [
    "retry", "max_response_bytes", "credentials_file", "api_key_ref", "api_key", "unknown",
])
def test_rejects_unknown_node_field_when_obsolete_or_literal_credentials_are_supplied(
    field: str,
) -> None:
    # Given a removed or unrecognized field alongside valid required settings.
    values = {**NODE, field: "private-input"}

    # When validating the current node contract.
    with pytest.raises(ValidationError) as raised:
        llm_schema.LlmNodeConfig.model_validate(values)

    # Then the field is forbidden instead of silently ignored or translated.
    assert raised.value.errors(include_input=False)[0]["type"] == "extra_forbidden"
    assert raised.value.errors(include_input=False)[0]["loc"] == (field,)


@pytest.mark.parametrize("values", [
    {}, {"default_node": "primary"}, {"nodes": {"primary": NODE}},
    {"default_node": "primary", "nodes": {}},
    {"default_node": "missing", "nodes": {"primary": NODE}},
    {"default_node": "", "nodes": {"primary": NODE}},
    {"default_node": None, "nodes": {"primary": NODE}},
    {"default_node": True, "nodes": {"primary": NODE}},
    {"default_node": "primary", "nodes": []},
    {"default_node": "primary", "nodes": {"primary": NODE}, "unknown": True},
    *({"default_node": name, "nodes": {name: NODE}} for name in (
        "", "name.with.dot", "name/with/path", "name with space", "\u00e9node", "node\n",
    )),
])
def test_rejects_llm_section_when_nodes_names_default_or_extra_fields_are_invalid(
    values: dict[str, JsonValue],
) -> None:
    # Given an invalid node mapping or default reference with otherwise valid node contents.
    # When validating the shared LLM section.
    with pytest.raises(ValidationError):
        llm_schema.LlmConfig.model_validate(values)

    # Then neither first-entry selection nor an unknown-field fallback accepts it.


def test_preserves_named_default_and_model_when_multiple_nodes_are_configured() -> None:
    # Given a default that is not the first mapping entry and significant model whitespace.
    values = {"default_node": "SECOND_2-node", "nodes": {
        "first": NODE, "SECOND_2-node": {**NODE, "model": "  model-\u00e9\U0001f642  "},
    }}

    # When validating the section.
    config = llm_schema.LlmConfig.model_validate(values)

    # Then the exact reference and Unicode model text survive.
    assert config.default_node == "SECOND_2-node"
    assert config.nodes[config.default_node].model == "  model-\u00e9\U0001f642  "


@pytest.mark.parametrize("node", [False, True], ids=["llm-section", "node"])
def test_rejects_mutation_when_llm_models_have_been_validated(node: bool) -> None:
    # Given shared schema models that may be reused across configuration consumers.
    config = llm_schema.LlmConfig.model_validate({
        "default_node": "primary", "nodes": {"primary": NODE},
    })

    owner = config.nodes["primary"] if node else config

    # When a consumer attempts to replace a validated field.
    with pytest.raises(ValidationError) as raised:
        setattr(owner, "model" if node else "default_node", "changed")

    # Then the configuration remains frozen.
    assert raised.value.errors(include_input=False)[0]["type"] == "frozen_instance"


def test_hides_reply_contents_when_consumers_format_automatic_representations() -> None:
    # Given private reply text and provider metadata carried by a domain reply.
    reply = LlmReply(text="private-reply", node="primary", model="private-model",
                     response_id="private-response-id", usage=LlmUsage(prompt_tokens=912345),
                     finish_reason="stop", complete=True)

    # When a consumer formats the automatic representation.
    representation = repr((reply, reply.usage))

    # Then only safe routing/completion information is visible.
    assert "primary" in representation
    assert "private-" not in representation
    assert "912345" not in representation


def test_preserves_unknown_usage_when_provider_does_not_supply_total() -> None:
    # Given independently reported prompt and completion counts without a total.
    # When the consumer stores the provider's usable usage fields.
    usage = LlmUsage(prompt_tokens=3, completion_tokens=2)

    # Then no arithmetic invents provider metadata that was not supplied.
    assert usage.prompt_tokens == 3
    assert usage.completion_tokens == 2
    assert usage.total_tokens is None


@pytest.mark.parametrize(("code", "status", "message"), [
    ("authentication_failed", 401, "LLM authentication failed"),
    ("total_timeout", None, "LLM total timeout exceeded"),
])
def test_preserves_safe_error_when_contextlib_restores_exception_traceback(
    code: LlmErrorCode, status: int | None, message: str,
) -> None:
    # Given a safe domain error crossing a real generator context manager.
    @contextmanager
    def managed_context() -> Iterator[None]:
        yield

    error = LlmError(code, status_code=status)

    # When contextlib restores the propagated exception's traceback.
    with pytest.raises(LlmError) as raised, managed_context():
        raise error

    # Then mutable exception machinery preserves identity and only fixed safe public details.
    assert raised.value is error
    assert raised.value.__traceback__ is not None
    assert (error.code, error.status_code, error.message) == (code, status, message)
    assert str(error) == message
