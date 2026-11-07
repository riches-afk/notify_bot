import asyncio
from dataclasses import dataclass

from relay_engine.contracts.plugins import PluginAdapter, ProcessorPluginCapabilities
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import Content, InboundMessage
from relay_engine.domain.processor_options import CompactOptions
from relay_engine.infrastructure.config_schema import ProcessorConfig
from tests.application.routing_fixture import historic_payload, snapshot_from


@dataclass(frozen=True, slots=True)
class FixedFactory:
    adapter: PluginAdapter
    options_schema: type[CompactOptions] = CompactOptions
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: ProcessorPluginCapabilities = ProcessorPluginCapabilities(
        frozenset({"json"}), frozenset({"json"}),
    )

    def create(self, config: CompactOptions) -> PluginAdapter:
        return self.adapter


class BlockingProcessor:
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.active = 0
        self.peak = 0

    async def process(self, message: InboundMessage) -> Content:
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.entered.set()
        try:
            await self.release.wait()
            return message.content
        finally:
            self.active -= 1


def blocking_snapshot() -> RoutingSnapshot:
    payload = historic_payload()
    route = payload.routes[0].model_copy(update={
        "processors": (ProcessorConfig(plugin="block"),),
    })
    return snapshot_from(payload.model_copy(update={"routes": (route,)}))
