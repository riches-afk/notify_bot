from collections.abc import Callable
from dataclasses import dataclass, field

from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonValue,
    SendResult,
)


@dataclass(frozen=True, slots=True)
class FakeClient:
    execution_policy: ClientExecutionPolicy
    capabilities: ClientCapabilities = field(default_factory=ClientCapabilities)

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        if destination != {"url_env": "TEST_DESTINATION"}:
            raise ValueConstraintError("invalid fake destination")

    async def send(self, request: DeliveryRequest) -> SendResult:
        return SendResult(remote_message_id=request.delivery_id)

    async def aclose(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class FakeClientFactory:
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[AppriseOptions] = AppriseOptions
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> FakeClient:
        return FakeClient(ClientExecutionPolicy(config.timeout_seconds, config.max_concurrency))


@dataclass(frozen=True, slots=True)
class InlineSendRunner:
    async def run(self, operation: Callable[[], SendResult]) -> SendResult:
        return operation()
