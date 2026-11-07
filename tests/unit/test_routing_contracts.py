from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, dataclass, fields
from datetime import UTC, datetime
from inspect import iscoroutinefunction, signature
from types import NoneType
from typing import get_type_hints
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.contracts.processing import Processor
from relay_engine.contracts.repository import DurableInboxRepository, InboxRepository
from relay_engine.contracts.routing import CompiledRoute, CompiledRoutingConfig
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import Content, InboundMessage, TextContent
from relay_engine.domain.routing import (
    EqualsCondition,
    ExistsCondition,
    InCondition,
    JsonPredicate,
    RoutePredicate,
    RoutingTarget,
)
from relay_engine.domain.routing_errors import RoutingError, RoutingErrorCode, RoutingFailure


@dataclass(frozen=True, slots=True)
class ContentProcessor:
    async def process(self, message: InboundMessage) -> Content | None:
        return message.content


class ProcessorContractTests(TestCase):
    def test_accepts_processor_when_async_process_is_structurally_present(self) -> None:
        """Given a structural adapter; When checking Processor; Then accept without inheritance."""
        adapter = ContentProcessor()

        accepted = isinstance(adapter, Processor)

        self.assertTrue(accepted)

    def test_rejects_processor_when_process_member_is_missing(self) -> None:
        """Given content rather than an adapter; When checking Processor; Then reject its shape."""
        content = TextContent(text="not a processor")

        accepted = isinstance(content, Processor)

        self.assertFalse(accepted)

    def test_retains_async_signature_when_processor_contract_is_inspected(self) -> None:
        """Given the processor port; When inspecting it; Then retain the typed async boundary."""
        annotations = get_type_hints(Processor.process)

        self.assertTrue(iscoroutinefunction(Processor.process))
        self.assertEqual(annotations, {"message": InboundMessage, "return": Content | None})


class RoutingValueTests(TestCase):
    def test_preserves_operands_when_conditions_are_composed(self) -> None:
        """Given presence/null/nested operands; When composing predicates; Then retain variants."""
        conditions: tuple[JsonPredicate, ...] = (
            ExistsCondition("status"),
            EqualsCondition("status", None),
            InCondition("status", (None, {"codes": [0, False]})),
        )

        predicates = tuple(RoutePredicate("json", condition) for condition in conditions)

        self.assertEqual(tuple(item.json_field for item in predicates), conditions)
        self.assertEqual(RoutePredicate(), RoutePredicate(None, None))
        self.assertEqual(conditions[1], EqualsCondition(path="status", value=None))

    def test_rejects_assignment_when_execution_values_are_frozen(self) -> None:
        """Given execution values; When assigning an existing field; Then refuse mutation."""
        values = (
            ExistsCondition("status"),
            EqualsCondition("status", None),
            InCondition("status", ("ready",)),
            RoutePredicate(),
            RoutingTarget("alerts", "notices", {"chat_id": 12}, frozenset({"text"})),
            RoutingFailure("processor_failed"),
            CompiledRoute("route", ("feed",), RoutePredicate(), (), ()),
            CompiledRoutingConfig("a" * 64, ()),
        )

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)

        for value in values:
            self.assertFalse(hasattr(value, "__dict__"))

    def test_uses_routing_failure_when_repository_port_is_inspected(self) -> None:
        """Given the future routing port; When inspecting failure input; Then use routing codes."""
        annotations = get_type_hints(InboxRepository.fail_routing)

        self.assertEqual(
            annotations, {"event_id": str, "failure": RoutingFailure, "return": NoneType}
        )
        self.assertEqual(
            tuple(signature(InboxRepository.fail_routing).parameters),
            ("self", "event_id", "failure"),
        )

    def test_adds_raw_snapshot_read_when_routing_port_is_inspected(self) -> None:
        """Given separate ports; When inspecting snapshot reads; Then extend only routing."""
        annotations = get_type_hints(InboxRepository.read_snapshot_for_routing)

        self.assertEqual(
            annotations, {"config_hash": str, "return": RoutingSnapshot | None}
        )
        self.assertTrue(iscoroutinefunction(InboxRepository.read_snapshot_for_routing))
        self.assertFalse(hasattr(DurableInboxRepository, "read_snapshot_for_routing"))


class RoutingErrorTests(TestCase):
    def test_exposes_only_code_when_error_has_private_context(self) -> None:
        """Given private cause/args; When formatting a routing error; Then expose only its code."""
        codes: tuple[RoutingErrorCode, ...] = (
            "processor_input_kind", "template_missing_field", "processor_failed",
            "plugin_missing", "plugin_incompatible", "snapshot_missing", "snapshot_incompatible",
        )

        for code in codes:
            error = RoutingError(code)
            error.args = ("private payload or credentials",)
            error.__cause__ = ValueError("private upstream response")

            with self.subTest(code=code):
                summary = str(error)

                self.assertEqual(summary, f"routing failed: {code}")
                self.assertEqual(RoutingFailure(error.code).code, code)

    def test_preserves_error_when_context_manager_restores_traceback(self) -> None:
        """Given a mutable typed error; When contextlib handles it; Then preserve the exception."""
        @contextmanager
        def managed_context() -> Iterator[None]:
            yield

        error = RoutingError("snapshot_incompatible")

        with self.assertRaises(RoutingError) as raised, managed_context():
            raise error

        self.assertIs(raised.exception, error)


class CompiledRoutingTests(IsolatedAsyncioTestCase):
    async def test_runs_adapter_when_compiled_config_is_consumed(self) -> None:
        """Given typed execution config; When calling its adapter; Then retain content and order."""
        message = InboundMessage(
            id="event", source_id="feed", dedup_key="upstream", occurred_at=None,
            received_at=datetime(2026, 1, 1, tzinfo=UTC), content=TextContent(text="hello"),
            attributes={}, route_config_hash="a" * 64,
        )
        target = RoutingTarget(
            "alerts", "notices", {"chat_id": 12, "flags": [False, None]}, frozenset({"text"}),
        )
        route = CompiledRoute(
            id="route", source_ids=("feed", "other"), predicate=RoutePredicate("text"),
            processors=(ContentProcessor(),), targets=(target,),
        )
        config = CompiledRoutingConfig(message.route_config_hash, (route,))

        content = await config.routes[0].processors[0].process(message)

        self.assertEqual(content, TextContent(text="hello"))
        self.assertEqual(config.routes, (route,))
        self.assertEqual(config.routes[0].targets, (target,))
