from dataclasses import dataclass
from pathlib import Path

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.matrix_yaml import capture_matrix_yaml
from relay_engine.infrastructure.matrix_yaml_edits import MatrixYamlError


@dataclass(frozen=True, slots=True)
class MatrixRegisteredIdentity:
    client_id: str
    enabled: bool
    target_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatrixIdentitiesReport:
    identities: tuple[MatrixRegisteredIdentity, ...]


def list_matrix_identities(path: Path) -> MatrixIdentitiesReport:
    """List YAML registrations without consulting credentials, state or plugin registries."""
    try:
        config = capture_matrix_yaml(path).document.config
    except MatrixYamlError:
        raise ConfigurationError(
            'matrix', 'registered Matrix identities could not be read',
        ) from None
    return MatrixIdentitiesReport(tuple(
        MatrixRegisteredIdentity(
            client.id, client.enabled,
            tuple(target.id for target in config.targets if target.client_id == client.id),
        )
        for client in config.clients if client.plugin == 'matrix_e2ee'
    ))
