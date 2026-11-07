from collections.abc import Callable
from dataclasses import FrozenInstanceError, fields
from inspect import iscoroutinefunction, signature
from types import NoneType
from typing import get_type_hints
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.contracts.client import Client
from relay_engine.contracts.client_execution import BlockingSendRunner
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.delivery import DispatchSettings, TargetDispatchLimit
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import (
    DeliveryRequest,
    JsonValue,
    SendResult,
    TextContent,
)
from tests.unit.client_execution_fixture import FakeClient, InlineSendRunner


class ClientExecutionContractTests(TestCase):
    def test_accepts_client_when_all_runtime_protocol_members_are_present(self) -> None:
        """Given a structural fake; When narrowing Client; Then accept its full contract."""
        adapter = FakeClient(ClientExecutionPolicy(7.5, 3))

        accepted = isinstance(adapter, Client)

        self.assertTrue(accepted)

    def test_rejects_client_when_factory_returns_non_client_adapter(self) -> None:
        """Given a runner instead of a client; When narrowing; Then reject its shape."""
        adapter = InlineSendRunner()

        accepted = isinstance(adapter, Client)

        self.assertFalse(accepted)

    def test_retains_typed_async_boundary_when_client_methods_are_inspected(self) -> None:
        """Given the frozen Client port; When inspecting methods; Then expose only domain types."""
        methods = (
            (Client.validate_destination,
             {"destination": dict[str, JsonValue], "return": NoneType}),
            (Client.send, {"request": DeliveryRequest, "return": SendResult}),
            (Client.aclose, {"return": NoneType}),
        )

        for method, expected in methods:
            with self.subTest(method=method.__name__):
                annotations = get_type_hints(method)

                self.assertTrue(iscoroutinefunction(method))
                self.assertEqual(annotations, expected)

    def test_omits_timeout_when_runner_signature_is_inspected(self) -> None:
        """Given application-owned execution; When inspecting the port; Then accept one callable."""
        annotations = get_type_hints(BlockingSendRunner.run)

        self.assertTrue(iscoroutinefunction(BlockingSendRunner.run))
        self.assertEqual(annotations, {
            "operation": Callable[[], SendResult], "return": SendResult,
        })
        self.assertEqual(tuple(signature(BlockingSendRunner.run).parameters), ("self", "operation"))


class DispatchValueTests(TestCase):
    def test_rejects_timeout_when_policy_value_is_nonpositive_or_nonfinite(self) -> None:
        """Given unusable deadlines; When composing a policy; Then raise the typed constraint."""
        for timeout in (0.0, -1.0, float("nan"), float("inf"), -float("inf")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueConstraintError):
                ClientExecutionPolicy(timeout, 2)

    def test_rejects_concurrency_when_policy_or_target_limit_is_nonpositive(self) -> None:
        """Given unusable capacity; When composing limits; Then reject before execution."""
        for concurrency in (0, -1, True):
            with self.subTest(concurrency=concurrency):
                with self.assertRaises(ValueConstraintError):
                    ClientExecutionPolicy(15.0, concurrency)
                with self.assertRaises(ValueConstraintError):
                    TargetDispatchLimit(concurrency)

    def test_uses_bounded_defaults_when_dispatch_settings_are_omitted(self) -> None:
        """Given no overrides; When composing settings; Then use four workers and serial targets."""
        settings = DispatchSettings()

        self.assertEqual((settings.global_concurrency, settings.lease_seconds), (4, 120))
        self.assertEqual((settings.scan_interval_seconds, settings.shutdown_grace_seconds), (1, 30))
        self.assertEqual(dict(settings.client_rate_limits), {})
        self.assertEqual(dict(settings.target_limits), {})
        self.assertEqual(TargetDispatchLimit(), TargetDispatchLimit(1, None))

    def test_rejects_controls_when_dispatch_values_are_nonpositive_or_nonfinite(self) -> None:
        """Given invalid operational controls; When composing settings; Then reject each control."""
        for concurrency in (0, -1, True):
            with self.subTest(concurrency=concurrency):
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(global_concurrency=concurrency)
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(lease_seconds=concurrency)
        for value in (0.0, -1.0, float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(scan_interval_seconds=value)
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(shutdown_grace_seconds=value)
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(client_rate_limits={"client": value})
                with self.assertRaises(ValueConstraintError):
                    TargetDispatchLimit(rate_per_second=value)

    def test_rejects_ids_when_operational_mapping_keys_are_invalid(self) -> None:
        """Given invalid client/target IDs; When composing settings; Then reject malformed keys."""
        for identifier in ("", "white space", "client.id", " client"):
            with self.subTest(identifier=identifier):
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(client_rate_limits={identifier: 1.0})
                with self.assertRaises(ValueConstraintError):
                    DispatchSettings(target_limits={identifier: TargetDispatchLimit()})

    def test_owns_mappings_when_callers_mutate_original_configuration(self) -> None:
        """Given caller-owned maps; When callers replace entries; Then retain immutable copies."""
        rates = {"notices": 2.0}
        targets = {"alerts": TargetDispatchLimit(3, 0.5)}
        settings = DispatchSettings(client_rate_limits=rates, target_limits=targets)

        rates["notices"] = 99.0
        targets.clear()

        self.assertEqual(dict(settings.client_rate_limits), {"notices": 2.0})
        self.assertEqual(dict(settings.target_limits), {"alerts": TargetDispatchLimit(3, 0.5)})
        self.assertFalse(hasattr(settings.client_rate_limits, "__setitem__"))
        self.assertFalse(hasattr(settings.target_limits, "__setitem__"))

    def test_rejects_assignment_when_execution_settings_are_frozen(self) -> None:
        """Given composed values; When assigning fields; Then preserve frozen slotted values."""
        values = (ClientExecutionPolicy(15.0, 2), DispatchSettings(), TargetDispatchLimit())

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)

        for value in values:
            self.assertFalse(hasattr(value, "__dict__"))


class ClientExecutionUsageTests(IsolatedAsyncioTestCase):
    async def test_sends_once_when_structural_client_is_consumed(self) -> None:
        """Given a typed client and request; When sending; Then preserve request identity."""
        client: Client = FakeClient(ClientExecutionPolicy(7.5, 3))
        request = DeliveryRequest(
            delivery_id="delivery", event_id="event", route_id="route", target_id="target",
            destination={"url_env": "TEST_DESTINATION"}, content=TextContent(text="hello"),
        )
        await client.validate_destination(request.destination)

        result = await client.send(request)

        self.assertEqual(result, SendResult(remote_message_id="delivery"))
        self.assertEqual(client.execution_policy, ClientExecutionPolicy(7.5, 3))
        await client.aclose()

    async def test_rejects_destination_when_local_semantics_are_invalid(self) -> None:
        """Given an invalid destination; When validating locally; Then fail without sending."""
        client: Client = FakeClient(ClientExecutionPolicy(15.0, 2))

        with self.assertRaises(ValueConstraintError):
            await client.validate_destination({"url_env": None})

    async def test_returns_domain_result_when_runner_executes_callable(self) -> None:
        """Given a runner port and domain operation; When running; Then return its result."""
        runner: BlockingSendRunner = InlineSendRunner()
        expected = SendResult(remote_message_id="remote")

        result = await runner.run(lambda: expected)

        self.assertIs(result, expected)
