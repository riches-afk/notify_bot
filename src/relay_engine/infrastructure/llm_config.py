import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import yaml
from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.llm_schema import LlmConfig
from relay_engine.infrastructure.secrets import SecretReference, SecretResolver
from relay_engine.infrastructure.yaml_loader import load_yaml


@dataclass(frozen=True, slots=True)
class ResolvedLlmConfiguration:
    config: LlmConfig
    api_keys: Mapping[str, str] = field(repr=False)


def require_llm_secret_references(config: LlmConfig | None, resolver: SecretResolver) -> None:
    if config is not None:
        for node in config.nodes.values():
            resolver.require(SecretReference(node.api_key_env), "llm")


def load_llm_configuration(
    path: Path, environment: Mapping[str, str] | None = None,
) -> ResolvedLlmConfiguration:
    failure: ConfigurationError | None = None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        failure = ConfigurationError("config", "configuration file could not be read")
    if failure is not None:
        raise failure
    try:
        raw = load_yaml(text)
    except (yaml.YAMLError, ConfigurationError):
        failure = ConfigurationError("yaml", "invalid or unsafe YAML")
    if failure is not None:
        raise failure
    try:
        root = RelayConfig.model_validate(raw)
    except ValidationError:
        failure = ConfigurationError("config", "invalid base configuration")
    if failure is not None:
        raise failure
    config = root.llm
    if config is None:
        raise ConfigurationError("llm", "LLM configuration is required")
    if os.environ.get("OPENAI_CUSTOM_HEADERS"):
        raise ConfigurationError("llm", "OPENAI_CUSTOM_HEADERS must be empty")
    resolver = SecretResolver(environment)
    api_keys: dict[str, str] = {}
    for node in config.nodes.values():
        name = node.api_key_env
        if name not in api_keys:
            try:
                key = resolver.get(name)
            except ConfigurationError:
                failure = ConfigurationError("llm", "configured API key is unset")
            if failure is not None:
                raise failure
            if not key.strip() or any(
                ord(character) < 32 or ord(character) > 126 for character in key
            ):
                raise ConfigurationError("llm", "a nonblank header-safe ASCII API key is required")
            api_keys[name] = key
    return ResolvedLlmConfiguration(config, MappingProxyType(api_keys))
