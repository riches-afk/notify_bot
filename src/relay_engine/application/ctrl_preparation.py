import os
import sys
from pathlib import Path
from time import time_ns
from typing import assert_never
from uuid import uuid4

from relay_engine.application.config_check import check_configuration
from relay_engine.application.matrix_credentials import matrix_credentials_context
from relay_engine.application.network_runtime import preflight_network
from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.streaming_source_runtime import _require_secrets
from relay_engine.clients.matrix_preparation import prepare_connection, prepare_room
from relay_engine.domain.ctrl_state import CtrlIntent
from relay_engine.domain.ctrl_values import (
    CredentialSelection,
    CtrlError,
    EnvironmentCredentials,
    FileCredentials,
)
from relay_engine.domain.database_binding import DatabaseBinding
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_digest import configuration_digest
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.database_binding import inspect_database_binding
from relay_engine.infrastructure.plugin_schemas import HttpOptions, WebSocketOptions
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity
from relay_engine.infrastructure.secrets import SecretResolver


def workspace_path(files: CtrlFiles, path: Path) -> Path:
    return Path(os.path.abspath(Path(files.workspace.path) / path))


def credential_selection(files: CtrlFiles, path: Path | None) -> CredentialSelection:
    return (EnvironmentCredentials() if path is None else
            FileCredentials(path=str(workspace_path(files, path))))


def credential_path(selection: CredentialSelection) -> Path | None:
    match selection:
        case EnvironmentCredentials():
            return None
        case FileCredentials(path=path):
            return Path(path)
        case unreachable:
            assert_never(unreachable)


def intended_database(intent: CtrlIntent) -> DatabaseBinding:
    return DatabaseBinding(Path(intent.database_path), intent.database_parent,
                           intent.database_identity)


def _local_preflight(parsed: ParsedConfiguration, secrets: SecretResolver) -> None:
    preflight_network(parsed.config, secrets=secrets)
    for source in parsed.config.sources:
        if source.enabled:
            match source.plugin:
                case 'http_json_poll':
                    options = HttpOptions.model_validate(source.options)
                    _require_secrets(options, secrets)
                    HttpJsonPollFactory(secrets).execution_settings(options)
                case 'ws_json':
                    _require_secrets(WebSocketOptions.model_validate(source.options), secrets)
    enabled = {client.id: client for client in parsed.config.clients if client.enabled}
    try:
        for client in enabled.values():
            if client.plugin == 'matrix_e2ee':
                prepare_connection(MatrixOptions.model_validate(client.options), secrets)
        for target in parsed.config.targets:
            bound_client = enabled.get(target.client_id)
            if bound_client is not None:
                secrets.get(target.destination['url_env'])
                if bound_client.plugin == 'matrix_e2ee':
                    prepare_room({key: value for key, value in target.destination.items()}, secrets)
    except SendError:
        raise ConfigurationError('preflight', 'local client credentials are invalid') from None


def prepare_start(
    files: CtrlFiles, config_path: Path, *, matrix_credentials: Path | None = None,
) -> CtrlIntent:
    path = workspace_path(files, config_path)
    selection = credential_selection(files, matrix_credentials)
    digest = configuration_digest(path)
    credentials = credential_path(selection)
    if credentials is None:
        parsed = check_configuration(path)
        secrets = SecretResolver()
    else:
        context = matrix_credentials_context(
            path, credentials, working_directory=Path(files.workspace.path),
        )
        parsed = check_configuration(path, environment=context.environment)
        secrets = SecretResolver(context.environment)
    _local_preflight(parsed, secrets)
    database = inspect_database_binding(
        workspace_path(files, Path(parsed.config.storage.sqlite_path)),
    )
    if configuration_digest(path) != digest:
        raise CtrlError('binding')
    return CtrlIntent(
        version=1, workspace=files.workspace, launch_id=uuid4().hex, operation_id=uuid4().hex,
        mode='detached', cwd=files.workspace.path, interpreter=sys.executable,
        interpreter_identity=file_identity(os.stat(sys.executable)), config_path=str(path),
        config_digest=digest, database_path=str(database.path), database_parent=database.parent,
        database_identity=database.existing, credentials=selection,
        boot_id=process_identity(os.getpid()).boot_id, created_at_ms=time_ns() // 1_000_000,
    )
