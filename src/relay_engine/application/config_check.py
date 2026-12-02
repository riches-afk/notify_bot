from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from relay_engine.application.matrix_credentials import (
    MatrixCredentialsContext,
    load_matrix_credentials,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_storage import MatrixClientId
from relay_engine.infrastructure.config import (
    ParsedConfiguration,
    _validation_error,
    parse_configuration,
)
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.yaml_loader import load_yaml


def check_configuration(
    path: Path, *, environment: Mapping[str, str] | None = None,
) -> ParsedConfiguration:
    return check_configuration_bundle(path, environment=environment).parsed


@dataclass(frozen=True, slots=True)
class CheckedConfiguration:
    parsed: ParsedConfiguration
    matrix_contexts: Mapping[MatrixClientId, MatrixCredentialsContext] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConfigurationCapture:
    text: str = field(repr=False)
    config: RelayConfig = field(repr=False)


def capture_configuration(path: Path) -> ConfigurationCapture:
    """Capture structural input once, before plugin, secret or ownership preflight."""
    if not path.is_file():
        raise ConfigurationError("config", "configuration file does not exist or is not a file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ConfigurationError("config", "configuration file could not be read") from None
    try:
        raw = load_yaml(text)
    except yaml.YAMLError:
        raise ConfigurationError("yaml", "invalid or unsafe YAML") from None
    try:
        config = RelayConfig.model_validate(raw)
    except ValidationError as error:
        raise _validation_error("config", error) from None
    return ConfigurationCapture(text, config)


def check_configuration_bundle(
    path: Path, *, environment: Mapping[str, str] | None = None,
) -> CheckedConfiguration:
    """Perform config preflight once and retain private Matrix contexts for the operation."""
    return check_configuration_text(capture_configuration(path).text, environment=environment)


def check_configuration_text(
    text: str, *, environment: Mapping[str, str] | None = None,
) -> CheckedConfiguration:
    """Normalize captured text and retain private contexts without rereading its path."""
    registry = builtin_registry()
    registry.discover()
    parsed = parse_configuration(text, registry, environment=environment)
    contexts = load_matrix_credentials(parsed.config, environment=environment)
    return CheckedConfiguration(parsed, contexts)
