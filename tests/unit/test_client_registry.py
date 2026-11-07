import asyncio
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.client_registry import client_registry
from relay_engine.clients.apprise_api import Apprise
from relay_engine.clients.factories import AppriseClientFactory
from relay_engine.contracts.client import Client
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ClientRegistryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.runner = ExecutorBlockingSendRunner(1)
        self.addAsyncCleanup(self.runner.aclose)
        self.secrets = SecretResolver({})

    async def test_constructs_bound_client_when_factory_is_called(self) -> None:
        """Given bound ports; When creating; Then don't resolve secrets or parse URLs."""
        factory = AppriseClientFactory(self.secrets, self.runner)
        with (
            patch.object(self.secrets, "get", side_effect=AssertionError("factory secret lookup")),
            patch.object(Apprise, "instantiate", side_effect=AssertionError("factory SDK parse")),
        ):
            client = factory.create(AppriseOptions(timeout_seconds=9, max_concurrency=3))

        self.assertIsInstance(client, Client)
        self.assertEqual(client.execution_policy, ClientExecutionPolicy(9.0, 3))
        self.assertEqual(client.capabilities.content_kinds, frozenset({"text", "json"}))
        self.assertFalse(client.capabilities.supports_reply)
        self.assertEqual((factory.api_version, factory.distribution_version), (1, "0.1.0"))
        await client.aclose()

    async def test_preserves_normalization_when_executable_client_registry_is_used(self) -> None:
        """Given frozen snapshot baselines; When binding real factory; Then preserve both hashes."""
        registry = client_registry(secrets=self.secrets, runner=self.runner, discover=False)
        example = await asyncio.to_thread(
            Path("configs/relay.example.yaml").read_text, encoding="utf-8",
        )
        cases = (
            (MINIMAL, "f012c703cb89d0dd89d9d20c8d1ee6578accbf265d6771bfb502ed9e43fc5bcf"),
            (example, "bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94"),
        )
        for text, expected_hash in cases:
            with self.subTest(config_hash=expected_hash):
                expected = parse_configuration(text, builtin_registry(), ENVIRONMENT)

                actual = parse_configuration(text, registry, ENVIRONMENT)

                self.assertEqual(actual, expected)
                self.assertEqual(actual.snapshot.config_hash, expected_hash)
        self.assertIsNone(registry.get("sources", "http_json_poll").factory)
        self.assertIsNotNone(registry.get("processors", "text_prefix").factory)
        plugin = registry.get("clients", "apprise")
        self.assertFalse(plugin.schema_only)
        assert plugin.factory is not None
        client = plugin.factory(plugin.options_schema.model_validate({"timeout_seconds": "9"}))
        self.assertIsInstance(client, Client)
        assert isinstance(client, Client)
        await client.aclose()

    async def test_discovers_once_when_registry_uses_default_discovery(self) -> None:
        """Given application composition; When discovering; Then register bound builtins first."""
        with patch.object(Registry, "discover") as discover:
            registry = client_registry(secrets=self.secrets, runner=self.runner)

        discover.assert_called_once_with()
        self.assertIsNotNone(registry.get("clients", "apprise").factory)

    async def test_rejects_duplicates_when_bound_name_is_already_registered(self) -> None:
        """Given a bound factory; When registering again; Then keep duplicate protection."""
        registry = client_registry(secrets=self.secrets, runner=self.runner, discover=False)

        with self.assertRaises(ConfigurationError):
            registry.register("clients", "apprise", AppriseClientFactory(self.secrets, self.runner))
