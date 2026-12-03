from hashlib import sha256
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.client_registry import client_registry
from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.client_instantiation import instantiate_client
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.clients.matrix_fixture import MatrixSecrets
from tests.unit.matrix_config_fixture import NamesOnlyEnvironment, matrix_text
from tests.unit.phase2_snapshot_fixture import PHASE2_RULES_JSON


class MatrixClientRegistryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.runner = ExecutorBlockingSendRunner(1)
        self.addAsyncCleanup(self.runner.aclose)
        self.secrets = MatrixSecrets()

    async def test_creates_inert_matrix_client_when_default_factory_is_selected(self) -> None:
        """Given a default registry; When creating Matrix; Then bind text-only without secrets."""
        with patch.dict("sys.modules", {"nio": None,
                                       "relay_engine.infrastructure.matrix_session": None}):
            registry = client_registry(secrets=self.secrets, runner=self.runner, discover=False)

            client = instantiate_client(registry, "matrix_e2ee", {"timeout_seconds": 19})

            self.addAsyncCleanup(client.aclose)
            self.assertIsInstance(client, MatrixClient)
            self.assertEqual(client.execution_policy, ClientExecutionPolicy(19, 1))
            self.assertEqual(client.capabilities.content_kinds, frozenset({"text"}))
            self.assertFalse(client.capabilities.supports_reply)
            self.assertEqual(self.secrets.lookups, [])
            plugin = registry.get("clients", "matrix_e2ee")
            self.assertIs(plugin.options_schema, MatrixOptions)
            self.assertFalse(plugin.schema_only)
            self.assertEqual(plugin.capabilities, ClientPluginCapabilities(frozenset({"text"})))
            self.assertEqual((plugin.api_version, plugin.distribution_version), (1, "0.1.0"))

    async def test_preserves_snapshot_when_executable_matrix_factory_is_registered(self) -> None:
        """Given historical wire bytes; When parsing executable bindings; Then retain their hash."""
        registry = client_registry(secrets=self.secrets, runner=self.runner, discover=False)
        expected = PHASE2_RULES_JSON.replace('"plugin":"apprise"', '"plugin":"matrix_e2ee"')
        expected = expected.replace("TELEGRAM_APPRISE_URL", "MATRIX_ROOM_ID")
        expected = expected.replace('"notices"', '"18446744073709551615"')

        parsed = parse_configuration(matrix_text(), registry, NamesOnlyEnvironment())

        self.assertEqual(parsed.snapshot.rules_json, expected)
        self.assertEqual(parsed.snapshot.config_hash, sha256(expected.encode()).hexdigest())
        self.assertEqual(parsed, parse_configuration(
            matrix_text(), builtin_registry(), NamesOnlyEnvironment(),
        ))
        self.assertEqual(self.secrets.lookups, [])

    async def test_registers_both_clients_when_entry_point_discovery_begins(self) -> None:
        """Given default discovery; When it begins; Then executable builtins are already present."""
        def discover(registry: Registry) -> None:
            self.assertFalse(registry.get("clients", "matrix_e2ee").schema_only)
            self.assertFalse(registry.get("clients", "apprise").schema_only)
            self.assertFalse(registry.get("processors", "json_to_text").schema_only)

        with patch.object(Registry, "discover", autospec=True, side_effect=discover) as discovery:
            client_registry(secrets=self.secrets, runner=self.runner)

        discovery.assert_called_once()
