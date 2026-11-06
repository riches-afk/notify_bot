import json
from dataclasses import dataclass
from typing import Final
from unittest import TestCase

from pydantic import BaseModel, JsonValue, ValidationError

from relay_engine.contracts.plugins import ProcessorPluginCapabilities
from relay_engine.domain.models import Content, InboundMessage
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import RouteConfig
from relay_engine.infrastructure.plugin_schemas import JsonFieldOptions
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL

OPERANDS: Final[tuple[dict[str, JsonValue], ...]] = (
    {"path": "status", "operator": "exists"},
    {"path": "status", "operator": "in", "values": [None, "ready", {"codes": [0, False]}]},
    {"path": "status", "operator": "equals", "value": None},
    {"path": "status", "operator": "equals", "value": {"codes": [0, False, None]}},
)


@dataclass(frozen=True, slots=True)
class OptionsRecorder:
    options: BaseModel

    async def process(self, message: InboundMessage) -> Content | None:
        raise AssertionError("the options recorder is not a runnable processor")


@dataclass(frozen=True, slots=True)
class RecordingFactory[OptionsT: BaseModel]:
    options_schema: type[OptionsT]
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: ProcessorPluginCapabilities = ProcessorPluginCapabilities(
        frozenset({"json"}), frozenset({"json"})
    )

    def create(self, config: OptionsT) -> OptionsRecorder:
        return OptionsRecorder(config)


class DefaultedOptions(JsonFieldOptions):
    case_sensitive: bool = True


def configured_processor(options: dict[str, JsonValue]) -> str:
    return MINIMAL.replace(
        'plugin: json_to_text\n        options: {template: "{title}", missing_field: reject}',
        f"plugin: record_options\n        options: {json.dumps(options)}",
    )


class FactoryOptionsTests(TestCase):
    def test_round_trips_options_when_python_dump_is_revalidated(self) -> None:
        """Given valid operands; When replaying an ordinary dump; Then retain their semantics."""
        for operand in OPERANDS:
            options = JsonFieldOptions.model_validate(operand)

            with self.subTest(operand=operand):
                document = options.model_dump()
                replayed = JsonFieldOptions.model_validate(document)

                self.assertEqual(replayed, options)
                self.assertEqual(set(document), set(operand))

    def test_round_trips_options_when_json_dumps_are_revalidated(self) -> None:
        """Given valid operands; When dumping JSON; Then retain only their active fields."""
        for operand in OPERANDS:
            options = JsonFieldOptions.model_validate(operand)

            with self.subTest(operand=operand):
                document = options.model_dump(mode="json")
                encoded = options.model_dump_json()

                self.assertEqual(document, operand)
                self.assertEqual(json.loads(encoded), operand)
                self.assertEqual(JsonFieldOptions.model_validate(document), options)
                self.assertEqual(JsonFieldOptions.model_validate_json(encoded), options)

    def test_receives_operands_when_registered_factory_uses_normalized_options(self) -> None:
        """Given a custom factory and config; When creating; Then receive validated operands."""
        registry = builtin_registry()
        registry.register("processors", "record_options", RecordingFactory(JsonFieldOptions))
        for operand in OPERANDS:
            parsed = parse_configuration(configured_processor(operand), registry, ENVIRONMENT)
            processor = parsed.config.routes[0].processors[0]
            plugin = registry.get("processors", processor.plugin)
            assert plugin.factory is not None
            options = plugin.options_schema.model_validate(processor.options)
            expected = JsonFieldOptions.model_validate(operand)

            with self.subTest(operand=operand):
                adapter = plugin.factory(options)

                self.assertEqual(adapter, OptionsRecorder(expected))

    def test_receives_operands_when_registered_factory_replays_snapshot_options(self) -> None:
        """Given serialized snapshot options; When creating; Then preserve every operand."""
        registry = builtin_registry()
        registry.register("processors", "record_options", RecordingFactory(JsonFieldOptions))
        for operand in OPERANDS:
            parsed = parse_configuration(configured_processor(operand), registry, ENVIRONMENT)
            document = json.loads(parsed.snapshot.rules_json)
            route = RouteConfig.model_validate(document["routes"][0])
            processor = route.processors[0]
            plugin = registry.get("processors", processor.plugin)
            assert plugin.factory is not None
            options = plugin.options_schema.model_validate(processor.options)
            expected = JsonFieldOptions.model_validate(operand)

            with self.subTest(operand=operand):
                adapter = plugin.factory(options)

                self.assertEqual(adapter, OptionsRecorder(expected))

    def test_keeps_defaults_when_registered_factory_uses_extended_options(self) -> None:
        """Given a schema default; When normalizing and creating; Then keep its effective value."""
        registry = builtin_registry()
        registry.register("processors", "record_options", RecordingFactory(DefaultedOptions))
        operand = OPERANDS[0]
        expected = DefaultedOptions.model_validate(operand)
        for overrides in ({}, {"case_sensitive": True}):
            parsed = parse_configuration(
                configured_processor({**operand, **overrides}), registry, ENVIRONMENT
            )
            processor = parsed.config.routes[0].processors[0]
            plugin = registry.get("processors", processor.plugin)
            assert plugin.factory is not None
            options = plugin.options_schema.model_validate(processor.options)

            with self.subTest(overrides=overrides):
                adapter = plugin.factory(options)

                self.assertEqual(adapter, OptionsRecorder(expected))
                self.assertEqual(processor.options, {**operand, "case_sensitive": True})

    def test_hashes_equally_when_irrelevant_values_null_or_defaults_are_explicit(self) -> None:
        """Given equivalent options; When snapshotting; Then omit irrelevant nulls consistently."""
        registry = builtin_registry()
        registry.register("processors", "record_options", RecordingFactory(DefaultedOptions))
        for operand in OPERANDS:
            if "values" in operand:
                continue
            baseline = parse_configuration(configured_processor(operand), registry, ENVIRONMENT)
            explicit = {**operand, "values": None, "case_sensitive": True}

            with self.subTest(operand=operand):
                expanded = parse_configuration(
                    configured_processor(explicit), registry, ENVIRONMENT
                )

                self.assertEqual(expanded.snapshot, baseline.snapshot)
                self.assertEqual(
                    expanded.config.routes[0].processors[0].options,
                    {**operand, "case_sensitive": True},
                )

    def test_changes_hash_when_active_operand_changes(self) -> None:
        """Given distinct operands; When snapshotting; Then preserve their different meanings."""
        registry = builtin_registry()
        registry.register("processors", "record_options", RecordingFactory(JsonFieldOptions))

        hashes = {
            parse_configuration(configured_processor(operand), registry, ENVIRONMENT)
            .snapshot.config_hash
            for operand in OPERANDS
        }

        self.assertEqual(len(hashes), len(OPERANDS))

    def test_rejects_options_when_operands_do_not_match_operator(self) -> None:
        """Given inappropriate operands; When validating; Then keep the strict input contract."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"operator": "exists", "value": None},
            {"operator": "exists", "values": []},
            {"operator": "equals"},
            {"operator": "equals", "value": None, "values": [None]},
            {"operator": "in"},
            {"operator": "in", "values": None},
            {"operator": "in", "values": []},
            {"operator": "in", "values": ["ready"], "value": None},
        )

        for operand in invalid:
            with self.subTest(operand=operand), self.assertRaises(ValidationError):
                JsonFieldOptions.model_validate({"path": "status", **operand})
