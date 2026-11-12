from relay_engine.application.matrix_runtime import create_matrix_session
from relay_engine.application.processor_registry import processor_registry
from relay_engine.clients.factories import AppriseClientFactory
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.contracts.client_execution import BlockingSendRunner
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.infrastructure.registry import Registry


def client_registry(
    *, secrets: SecretProvider, runner: BlockingSendRunner, discover: bool = True,
) -> Registry:
    registry = processor_registry(discover=False, include_client_schemas=False)
    registry.register("clients", "apprise", AppriseClientFactory(secrets, runner))
    registry.register("clients", "matrix_e2ee", MatrixClientFactory(secrets, create_matrix_session))
    if discover:
        registry.discover()
    return registry
