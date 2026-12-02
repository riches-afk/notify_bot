from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from relay_engine.application.matrix_credentials import (
    MatrixCredentialsContext,
    load_matrix_credentials,
)
from relay_engine.domain.matrix_storage import MatrixClientId
from relay_engine.infrastructure.config import (
    ParsedConfiguration,
    parse_configuration,
)
from relay_engine.infrastructure.config_capture import ConfigurationCapture as ConfigurationCapture
from relay_engine.infrastructure.config_capture import (
    capture_configuration as capture_structural_configuration,
)
from relay_engine.infrastructure.registry import builtin_registry


def check_configuration(
    path: Path, *, environment: Mapping[str, str] | None = None,
) -> ParsedConfiguration:
    return check_configuration_bundle(path, environment=environment).parsed


@dataclass(frozen=True, slots=True)
class CheckedConfiguration:
    parsed: ParsedConfiguration
    matrix_contexts: Mapping[MatrixClientId, MatrixCredentialsContext] = field(repr=False)


def capture_configuration(path: Path) -> ConfigurationCapture:
    """Capture structural input once, before plugin, secret or ownership preflight."""
    return capture_structural_configuration(path)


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
