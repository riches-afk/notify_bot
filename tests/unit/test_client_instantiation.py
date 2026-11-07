import asyncio
import logging
import threading
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from pydantic import BaseModel

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.contracts.plugins import ClientPluginCapabilities, ProcessorPluginCapabilities
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import ClientCapabilities
from relay_engine.infrastructure.client_instantiation import instantiate_client
from relay_engine.infrastructure.config_schema import ClientConfig
from relay_engine.infrastructure.registry import RegisteredPlugin, Registry, builtin_registry
from tests.application.client_runtime_fixture import (
    RecordingClient,
    RecordingFactory,
    RecordingSecrets,
    runtime_config,
    turn,
)
from tests.unit.client_execution_fixture import FakeClientFactory


class DescriptorRegistry(Registry):
    def __init__(self, descriptor: RegisteredPlugin) -> None:
        super().__init__()
        self.descriptor = descriptor

    def get(self, group: str, name: str) -> RegisteredPlugin:
        return self.descriptor


class ClientInstantiationTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.registry = Registry()
        self.factory = RecordingFactory()
        self.registry.register("clients", "recording", self.factory)
        self.descriptor = self.registry.get("clients", "recording")

    async def test_returns_exact_instance_when_options_are_normalized(self) -> None:
        """Given a registered factory; When instantiating; Then return its normalized client."""
        client = instantiate_client(self.registry, "recording", {"timeout_seconds": "9"})

        self.assertIs(client, self.factory.clients[0])
        self.assertEqual(client.execution_policy, ClientExecutionPolicy(9, 2))
        await client.aclose()

    async def test_rejects_unavailable_when_plugin_is_missing(self) -> None:
        """Given no plugin; When instantiating; Then expose only a safe permanent error."""
        with self.assertRaises(SendError) as raised:
            instantiate_client(Registry(), "secret-name", {})

        self.assertEqual((raised.exception.category, raised.exception.code),
                         ("permanent", "client_unavailable"))
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn("secret-name", str(raised.exception))

    async def test_rejects_incompatible_when_descriptor_is_not_executable_client(self) -> None:
        """Given incompatible metadata; When instantiating; Then never call the factory."""
        variants = (
            replace(self.descriptor, api_version=2),
            replace(self.descriptor, factory=None),
            replace(self.descriptor, schema_only=True),
            replace(self.descriptor, capabilities=ProcessorPluginCapabilities(
                frozenset({"text"}), frozenset({"text"}),
            )),
            builtin_registry().get("clients", "apprise"),
        )
        for descriptor in variants:
            with self.subTest(descriptor=descriptor), self.assertRaises(SendError) as raised:
                instantiate_client(DescriptorRegistry(descriptor), "recording", {})
            self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertEqual(self.factory.clients, [])

    async def test_rejects_incompatible_when_options_are_invalid(self) -> None:
        """Given secret-bearing invalid options; When parsing; Then expose no parser details."""
        with self.assertRaises(SendError) as raised:
            instantiate_client(self.registry, "recording", {"timeout_seconds": "secret-option"})

        self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertNotIn("secret-option", str(raised.exception))
        self.assertEqual(self.factory.clients, [])

    async def test_rejects_incompatible_when_descriptor_factory_is_not_callable(self) -> None:
        """Given a malformed descriptor; When instantiating; Then reject without a TypeError."""
        descriptor = replace(self.descriptor)
        object.__setattr__(descriptor, "factory", "secret-factory-value")

        with self.assertRaises(SendError) as raised:
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

        self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertNotIn("secret-factory-value", str(raised.exception))
        self.assertEqual(self.factory.clients, [])

    async def test_preserves_error_when_factory_raises_configuration_error(self) -> None:
        """Given a factory configuration defect; When constructing; Then don't map lookup errors."""
        from relay_engine.domain.errors import ConfigurationError

        failure = ConfigurationError("factory", "synthetic defect")
        def create(options: BaseModel) -> RecordingClient:
            raise failure
        descriptor = replace(self.descriptor, factory=create)

        with self.assertRaises(ConfigurationError) as raised:
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

        self.assertIs(raised.exception, failure)

    async def test_preserves_error_when_factory_has_unexpected_bug(self) -> None:
        """Given a factory LookupError; When constructing; Then preserve the unexpected defect."""
        self.factory.failure_at = 0

        with self.assertRaises(LookupError) as raised:
            instantiate_client(self.registry, "recording", {})

        self.assertIs(raised.exception, self.factory.failure)

    async def test_preserves_error_when_factory_declares_send_failure(self) -> None:
        """Given a declared send failure; When constructing; Then propagate the exact error."""
        failure = SendError("permanent", code="secret_missing")

        def create_failure() -> RecordingClient:
            raise failure

        descriptor = replace(self.descriptor, factory=lambda options: create_failure())
        with self.assertRaises(SendError) as raised:
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

        self.assertIs(raised.exception, failure)

    async def test_rejects_incompatible_when_adapter_has_wrong_shape(self) -> None:
        """Given an external adapter with invalid fields; When constructing; Then reject safely."""
        for attribute in ("capabilities", "execution_policy"):
            client = RecordingClient("bad", [])
            object.__setattr__(client, attribute, "wrong")

            def create(options: BaseModel, instance: RecordingClient = client) -> RecordingClient:
                return instance

            descriptor = replace(self.descriptor, factory=create)
            with self.subTest(attribute=attribute), self.assertRaises(SendError) as raised:
                instantiate_client(DescriptorRegistry(descriptor), "recording", {})
            self.assertEqual(raised.exception.code, "client_incompatible")

    async def test_rejects_incompatible_when_factory_returns_processor(self) -> None:
        """Given a wrong adapter kind; When constructing; Then reject without attribute errors."""
        from tests.application.delivery_binding_fixture import TripwireProcessor

        descriptor = replace(self.descriptor, factory=lambda options: TripwireProcessor())
        with self.assertRaises(SendError) as raised:
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

        self.assertEqual(raised.exception.code, "client_incompatible")

    async def test_rejects_incompatible_when_runtime_field_is_missing(self) -> None:
        """Given incomplete Client fields; When constructing; Then reject safely."""
        for attribute in ("capabilities", "execution_policy"):
            client = RecordingClient("bad", [])
            object.__delattr__(client, attribute)

            def create(options: BaseModel, instance: RecordingClient = client) -> RecordingClient:
                return instance

            descriptor = replace(self.descriptor, factory=create)
            with self.subTest(attribute=attribute), self.assertRaises(SendError) as raised:
                instantiate_client(DescriptorRegistry(descriptor), "recording", {})
            self.assertEqual(raised.exception.code, "client_incompatible")

    async def test_rejects_incompatible_when_runtime_content_kinds_are_disjoint(self) -> None:
        """Given disjoint advertised/actual kinds; When constructing; Then reject mismatch."""
        client = RecordingClient("bad", [], capabilities=ClientCapabilities(
            content_kinds=frozenset({"json"}),
        ))
        descriptor = replace(self.descriptor, capabilities=ClientPluginCapabilities(
            frozenset({"text"}),
        ), factory=lambda options: client)

        with self.assertRaises(SendError) as raised:
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

        self.assertEqual(raised.exception.code, "client_incompatible")

    async def test_preserves_policy_error_when_constructor_rejects_value(self) -> None:
        """Given an invalid policy constructor; When constructing; Then don't hide its defect."""
        def invalid_policy() -> RecordingClient:
            return RecordingClient("bad", [], ClientExecutionPolicy(0, 1))

        descriptor = replace(self.descriptor, factory=lambda options: invalid_policy())
        with self.assertRaises(ValueConstraintError):
            instantiate_client(DescriptorRegistry(descriptor), "recording", {})

    async def test_rejects_lease_when_actual_factory_policy_exceeds_options(self) -> None:
        """Given a longer actual timeout; When opening; Then reject and close that Client."""
        client = RecordingClient("unsafe", [], ClientExecutionPolicy(116, 2))
        descriptor = replace(self.descriptor, factory=lambda options: client)

        with self.assertRaises(ValueConstraintError):
            async with open_client_runtime(
                runtime_config(), secrets=RecordingSecrets(),
                registry=DescriptorRegistry(descriptor), client_ids=("first",),
            ):
                self.fail("actual policy must govern the lease")

        self.assertEqual(client.events, ["client:unsafe"])

    async def test_accepts_real_contract_fake_when_registered_normally(self) -> None:
        """Given the existing execution fixture; When constructing; Then satisfy the public port."""
        registry = Registry()
        registry.register("clients", "fake", FakeClientFactory())

        client = instantiate_client(registry, "fake", {})

        self.assertEqual(client.capabilities, ClientCapabilities())
        await client.validate_destination({"url_env": "TEST_DESTINATION"})
        await client.aclose()


class ClientRuntimeSdkTests(IsolatedAsyncioTestCase):
    async def test_constructs_sdk_client_when_no_secret_is_available(self) -> None:
        """Given no credentials; When opening; Then discover once without URL parsing."""
        from relay_engine.clients.apprise_api import Apprise

        config = runtime_config().model_copy(update={"clients": (
            ClientConfig(id="first", plugin="apprise"),
        )})
        secrets = RecordingSecrets()
        with patch.object(Registry, "discover") as discover, patch.object(
            Apprise, "instantiate", side_effect=AssertionError("startup SDK parse"),
        ):
            async with open_client_runtime(config, secrets=secrets) as runtime:
                self.assertEqual(tuple(runtime.clients), ("first",))
                self.assertEqual(runtime.clients["first"].execution_policy,
                                 ClientExecutionPolicy(15, 2))
                self.assertEqual(secrets.lookups, [])
        discover.assert_called_once_with()
        with self.assertRaises(ValueConstraintError):
            await runtime.clients["first"].validate_destination({"url_env": "FIRST_URL"})

    async def test_drains_sdk_preflight_when_context_exit_is_cancelled(self) -> None:
        """Given no-send SDK preflight; When cancelling exit; Then protect its physical tail."""
        from tests.clients.apprise_fixture import LoopbackServer

        server = LoopbackServer()
        serving = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        serving.start()
        loop, started, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

        class GatedSecrets(RecordingSecrets):
            def get(self, name: str) -> str:
                loop.call_soon_threadsafe(started.set)
                if not release.wait(5):
                    raise TimeoutError("SDK preflight gate")
                return super().get(name)

        secrets = GatedSecrets({"FIRST_URL": server.url})
        config = runtime_config().model_copy(update={"clients": (
            ClientConfig(id="first", plugin="apprise"),
        )})
        filters = tuple(logging.getLogger("apprise").filters)
        try:
            with patch.object(Registry, "discover"):
                context = open_client_runtime(config, secrets=secrets)
                runtime = await context.__aenter__()
                validating = asyncio.create_task(runtime.clients["first"].validate_destination(
                    {"url_env": "FIRST_URL"},
                ))
                await started.wait()
                closing = asyncio.create_task(context.__aexit__(None, None, None))
                for _ in range(3):
                    await turn()
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
                    self.assertNotEqual(tuple(logging.getLogger("apprise").filters), filters)
                release.set()
                await validating
                with self.assertRaises(asyncio.CancelledError):
                    await closing
            self.assertEqual(secrets.lookups, ["FIRST_URL"])
            self.assertEqual(server.records.qsize(), 0)
            self.assertEqual(tuple(logging.getLogger("apprise").filters), filters)
        finally:
            release.set()
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            serving.join()
