from functools import partial

from relay_engine.application.matrix_credentials import MatrixCredentialsContext
from relay_engine.application.matrix_runtime import create_matrix_session
from relay_engine.application.processor_registry import processor_registry
from relay_engine.clients.factories import AppriseClientFactory
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.contracts.client_execution import BlockingSendRunner
from relay_engine.contracts.matrix_session import MatrixSessionFactory
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.registry import Registry


def client_registry(
    *, secrets: SecretProvider, runner: BlockingSendRunner, discover: bool = True,
    proxy: Socks5Proxy | None = None,
    matrix_context: MatrixCredentialsContext | None = None,
) -> Registry:
    registry = processor_registry(discover=False, include_client_schemas=False)
    registry.register("clients", "apprise", AppriseClientFactory(secrets, runner))
    session_factory: MatrixSessionFactory = (
        create_matrix_session if proxy is None else partial(create_matrix_session, proxy=proxy)
    )
    matrix_secrets = secrets if matrix_context is None else matrix_context.secrets
    if matrix_context is not None and matrix_context.required_room is not None:
        session_factory = partial(create_matrix_session, proxy=proxy,
                                  required_matrix_room=matrix_context.required_room)
    registry.register("clients", "matrix_e2ee", MatrixClientFactory(
        matrix_secrets, session_factory,
    ))
    if discover:
        registry.discover()
    return registry
