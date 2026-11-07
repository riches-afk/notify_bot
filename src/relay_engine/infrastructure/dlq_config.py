from pathlib import Path

import yaml
from pydantic import ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.yaml_loader import load_yaml


def dlq_storage_settings(config: RelayConfig) -> SqliteSettings:
    path = config.storage.sqlite_path
    if (not path.strip() or "\x00" in path or "${" in path
            or path == ":memory:" or path.startswith("file:")):
        raise ConfigurationError("storage.sqlite_path", "a local database file path is required")
    return SqliteSettings(
        Path(path), busy_timeout_ms=config.storage.busy_timeout_ms,
        max_event_bytes=config.engine.max_event_bytes,
        max_batch_events=config.engine.max_batch_events,
    )


def read_dlq_configuration(path: Path) -> RelayConfig:
    if "\x00" in str(path):
        raise ConfigurationError("config", "configuration file could not be read")
    try:
        raw = load_yaml(path.read_text(encoding="utf-8"))
        config = RelayConfig.model_validate(raw)
    except (OSError, UnicodeError):
        raise ConfigurationError("config", "configuration file could not be read") from None
    except yaml.YAMLError:
        raise ConfigurationError("yaml", "invalid or unsafe YAML") from None
    except ValidationError:
        raise ConfigurationError("config", "invalid base configuration") from None
    dlq_storage_settings(config)
    return config
