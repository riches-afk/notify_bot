from pathlib import Path

from relay_engine.infrastructure.config import ParsedConfiguration, load_configuration
from relay_engine.infrastructure.registry import builtin_registry


def check_configuration(path: Path) -> ParsedConfiguration:
    registry = builtin_registry()
    registry.discover()
    return load_configuration(path, registry)
