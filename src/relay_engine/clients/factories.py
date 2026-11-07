from dataclasses import dataclass

from relay_engine.clients.apprise_client import AppriseClient
from relay_engine.contracts.client import Client
from relay_engine.contracts.client_execution import BlockingSendRunner
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.client_options import AppriseOptions


@dataclass(frozen=True, slots=True)
class AppriseClientFactory:
    secrets: SecretProvider
    runner: BlockingSendRunner
    options_schema: type[AppriseOptions] = AppriseOptions
    api_version: int = 1
    distribution_version: str = "0.1.0"
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> Client:
        return AppriseClient(config, self.secrets, self.runner)
