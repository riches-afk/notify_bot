from collections.abc import Mapping
from pathlib import Path

from relay_engine.infrastructure.config import ParsedConfiguration, load_configuration
from relay_engine.infrastructure.registry import builtin_registry


def check_configuration(
    path: Path, *, environment: Mapping[str, str] | None = None,
) -> ParsedConfiguration:
    registry = builtin_registry()
    registry.discover()
    return load_configuration(path, registry, environment=environment)
