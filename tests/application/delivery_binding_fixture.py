from dataclasses import dataclass, field
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.processor_registry import processor_registry
from relay_engine.contracts.client import Client
from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.contracts.source import Source
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.models import (
    ClientCapabilities,
    Content,
    DeliveryRequest,
    InboundMessage,
    JsonValue,
    SendResult,
    TextContent,
)
from relay_engine.domain.processor_options import JsonToTextOptions
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from relay_engine.infrastructure.registry import RegisteredPlugin, Registry, builtin_registry
from tests.unit.config_fixture import MINIMAL


@dataclass(slots=True)
class BindingClient:
    capabilities: ClientCapabilities = field(default_factory=ClientCapabilities)
    execution_policy: ClientExecutionPolicy = ClientExecutionPolicy(15, 2)
    destinations: list[dict[str, JsonValue]] = field(default_factory=list)
    failure: SendError | RuntimeError | ConfigurationError | None = None
    mutate: bool = False

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        self.destinations.append(destination.copy())
        if self.mutate:
            destination["url_env"] = "MUTATED"
        if self.failure is not None:
            raise self.failure

    async def send(self, request: DeliveryRequest) -> SendResult:
        raise AssertionError("preflight must not send")

    async def aclose(self) -> None:
        raise AssertionError("preflight must not close clients")


@dataclass(frozen=True, slots=True)
class BindingClientFactory:
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[AppriseOptions] = AppriseOptions
    capabilities: ClientPluginCapabilities = ClientPluginCapabilities(frozenset({"text", "json"}))

    def create(self, config: AppriseOptions) -> BindingClient:
        raise AssertionError("preflight must not create clients")


@dataclass(frozen=True, slots=True)
class TripwireSourceFactory:
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[HttpOptions] = HttpOptions
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"json"}))

    def create(self, config: HttpOptions) -> Source:
        raise AssertionError("preflight must not create sources")


@dataclass(frozen=True, slots=True)
class TripwireProcessor:
    async def process(self, message: InboundMessage) -> Content | None:
        raise AssertionError("preflight must not process messages")


@dataclass(frozen=True, slots=True)
class RecordingProcessorFactory:
    templates: list[str] = field(default_factory=list)
    failure: RuntimeError | None = None
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[JsonToTextOptions] = JsonToTextOptions
    capabilities: ProcessorPluginCapabilities = ProcessorPluginCapabilities(
        frozenset({"json"}), frozenset({"text"}),
    )

    def create(self, config: JsonToTextOptions) -> TripwireProcessor:
        if self.failure is not None:
            raise self.failure
        self.templates.append(config.template)
        return TripwireProcessor()


class DescriptorRegistry(Registry):
    def __init__(self, base: Registry, descriptor: RegisteredPlugin) -> None:
        super().__init__()
        self.base = base
        self.descriptor = descriptor

    def get(self, group: str, name: str) -> RegisteredPlugin:
        if group == "clients" and name == "apprise":
            return self.descriptor
        return self.base.get(group, name)


def binding_registry(*, processors: bool = True) -> Registry:
    registry = (
        processor_registry(discover=False, include_client_schemas=False)
        if processors else builtin_registry(
            include_processor_schemas=False, include_client_schemas=False,
        )
    )
    registry.register("clients", "apprise", BindingClientFactory())
    registry.register("sources", "tripwire", TripwireSourceFactory())
    return registry


class DeliveryBindingFixture(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.registry = binding_registry()
        parsed = parse_configuration(
            MINIMAL, self.registry, {"TELEGRAM_APPRISE_URL": "placeholder"},
        )
        self.config = parsed.config
        self.snapshot = parsed.snapshot
        self.client = BindingClient()
        self.clients: dict[str, Client] = {"notices": self.client}
        self.candidate = DeliveryCandidate(
            DeliveryRequest(
                delivery_id="delivery", event_id="event", route_id="route", target_id="alerts",
                destination={"url_env": "TELEGRAM_APPRISE_URL"}, content=TextContent(text="final"),
            ), "notices", self.snapshot.config_hash,
        )
