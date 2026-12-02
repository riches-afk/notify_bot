from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import _validation_error
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.yaml_loader import load_yaml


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
