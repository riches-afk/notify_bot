from dataclasses import dataclass, replace
from typing import Never
from unittest import TestCase

from pydantic import ValidationError

from relay_engine.contracts.plugins import ClientPluginCapabilities, PluginAdapter
from relay_engine.domain.models import Content, InboundMessage
from relay_engine.domain.processor_options import CompactOptions, JsonFieldOptions, PrefixOptions
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import ProcessorConfig
from relay_engine.infrastructure.processor_instantiation import instantiate_processor
from relay_engine.infrastructure.registry import RegisteredPlugin, Registry
from tests.application.processor_fixture import FixedFactory
from tests.unit.test_factory_options import OPERANDS, OptionsRecorder, RecordingFactory


@dataclass(frozen=True, slots=True)
class ClosedSource:
    async def aclose(self) -> None:
        return


@dataclass(frozen=True, slots=True)
class Passthrough:
    async def process(self, message: InboundMessage) -> Content:
        return message.content


class WrongGroupRegistry(Registry):
    def get(self, group: str, name: str) -> RegisteredPlugin:
        return replace(super().get(group, name), capabilities=ClientPluginCapabilities(
            frozenset({"json"}),
        ))


@dataclass(frozen=True, slots=True)
class BuggyFactory(FixedFactory):
    def create(self, config: CompactOptions) -> Never:
        raise TypeError("unexpected plugin implementation defect")


@dataclass(frozen=True, slots=True)
class InternallyInvalidFactory(FixedFactory):
    def create(self, config: CompactOptions) -> PluginAdapter:
        PrefixOptions.model_validate({})
        return self.adapter


class ProcessorInstantiationTests(TestCase):
    def test_preserves_operands_when_factory_receives_validated_historic_options(self) -> None:
        # Given all presence-sensitive JSON operand forms.
        registry = Registry()
        registry.register("processors", "record", RecordingFactory(JsonFieldOptions))
        for operand in OPERANDS:
            config = ProcessorConfig(plugin="record", options=operand)

            # When the infrastructure boundary instantiates the processor.
            processor, _ = instantiate_processor(registry, config)

            # Then ordinary factory revalidation retains equals-null and exists semantics.
            self.assertEqual(processor, OptionsRecorder(JsonFieldOptions.model_validate(operand)))

    def test_rejects_adapter_when_factory_returns_a_non_processor(self) -> None:
        # Given a factory with valid metadata that actually returns another adapter kind.
        registry = Registry()
        registry.register("processors", "wrong", FixedFactory(ClosedSource()))

        # When the runtime-checkable processor boundary is crossed.
        with self.assertRaises(RoutingError) as failure:
            instantiate_processor(registry, ProcessorConfig(plugin="wrong"))

        # Then it is incompatible rather than a later AttributeError during routing.
        self.assertEqual(failure.exception.code, "plugin_incompatible")

    def test_rejects_capabilities_when_registry_metadata_has_wrong_group(self) -> None:
        # Given a deliberately inconsistent registry result.
        registry = WrongGroupRegistry()
        registry.register("processors", "wrong", FixedFactory(Passthrough()))

        # When creating a processor with client capabilities.
        with self.assertRaises(RoutingError) as failure:
            instantiate_processor(registry, ProcessorConfig(plugin="wrong"))

        # Then the narrow boundary reports incompatibility.
        self.assertEqual(failure.exception.code, "plugin_incompatible")

    def test_propagates_bug_when_factory_itself_raises_unexpected_type_error(self) -> None:
        # Given valid options and a buggy factory implementation.
        registry = Registry()
        registry.register("processors", "bug", BuggyFactory(Passthrough()))

        # When create raises an unexpected exception.
        with self.assertRaises(TypeError):
            instantiate_processor(registry, ProcessorConfig(plugin="bug"))

    def test_propagates_validation_bug_when_factory_validates_unrelated_internal_data(self) -> None:
        # Given valid external options but invalid plugin-internal data.
        registry = Registry()
        registry.register("processors", "bug", InternallyInvalidFactory(Passthrough()))

        # When create raises a Pydantic error outside the options boundary.
        with self.assertRaises(ValidationError):
            instantiate_processor(registry, ProcessorConfig(plugin="bug"))
