from dataclasses import dataclass, field

from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.contracts.client import Client
from relay_engine.contracts.matrix_session import MatrixSessionFactory
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.matrix_options import MatrixOptions


@dataclass(frozen=True, slots=True)
class MatrixClientFactory:
    secrets: SecretProvider = field(repr=False)
    session_factory: MatrixSessionFactory = field(repr=False)
    options_schema: type[MatrixOptions] = MatrixOptions
    api_version: int = 1
    distribution_version: str = "0.1.0"
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text"}))

    def create(self, config: MatrixOptions) -> Client:
        return MatrixClient(config, self.secrets, self.session_factory)
