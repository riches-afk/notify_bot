from unittest.mock import patch

from relay_engine.application.matrix_operations import (
    inspect_matrix,
    matrix_devices,
    provision_matrix,
    trust_matrix,
    untrust_matrix,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_operations import MatrixOperationSelection, MatrixTrustProof
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import SourceConfig
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from tests.application.matrix_registry_wiring_fixture import MatrixRegistryWiringFixture
from tests.application.test_network_runtime import proxy_configuration
from tests.unit.test_network_proxy_enabled import proxy_text


class MatrixOperatorProxyBindingTests(MatrixRegistryWiringFixture):
    def setUp(self) -> None:
        super().setUp()
        self.config = proxy_configuration(self.parsed, authenticated=True).config
        self.write_config()
        self.selection = MatrixOperationSelection(self.config_path, self.client_id, "alerts")
        self.proof = MatrixTrustProof("@peer:example.invalid", "PEER", "ed25519", "curve25519")

    def test_skips_proxy_secrets_when_offline_actions_bind_matrix_identity(self) -> None:
        """Given missing proxy secrets/plugins; When offline; Then keep local binding cold."""
        self.config = self.config.model_copy(update={
            "sources": (SourceConfig(id="unused", plugin="unavailable"),),
        })
        self.write_config()

        def resolve(resolver: SecretResolver, name: str) -> str:
            return self.secrets.get(name)

        with (patch.dict("os.environ", self.secrets.values, clear=True),
              patch.object(SecretResolver, "get", autospec=True, side_effect=resolve),
              patch("socket.create_connection", side_effect=AssertionError("offline network")),
              patch("sqlite3.connect", side_effect=AssertionError("binding store access")),
              patch(
                  "relay_engine.application.matrix_operations.inspect_matrix_identity",
              ) as inspect,
              patch("relay_engine.application.matrix_operations.untrust_matrix_device") as untrust):
            inspect_matrix(self.selection)
            untrust_matrix(self.selection, "@peer:example.invalid", "PEER")

        self.assertIsNone(inspect.call_args.args[0].proxy)
        self.assertIsNone(untrust.call_args.args[0].proxy)
        self.assertNotIn("PROXY_USER", self.secrets.lookups)
        self.assertNotIn("PROXY_PASSWORD", self.secrets.lookups)
        self.assertEqual((self.store / "crypto.db").read_bytes(), b"")

    async def test_projects_proxy_when_each_network_operator_prepares_resources(self) -> None:
        """Given proxy authentication; When network actions bind; Then all receive that policy."""
        environment = {
            **self.secrets.values, "PROXY_USER": "private-user",
            "PROXY_PASSWORD": "private-password",
        }
        with (patch.dict("os.environ", environment, clear=True),
              patch("socket.create_connection", side_effect=AssertionError("binding network")),
              patch("sqlite3.connect", side_effect=AssertionError("binding store access")),
              patch(
                  "relay_engine.application.matrix_operations.provision_matrix_identity",
              ) as create,
              patch("relay_engine.application.matrix_operations.list_matrix_devices") as devices,
              patch("relay_engine.application.matrix_operations.trust_matrix_device") as trust):
            await provision_matrix(self.selection, resume=True)
            await matrix_devices(self.selection)
            await trust_matrix(self.selection, self.proof)

        for operation in (create, devices, trust):
            self.assertEqual(operation.call_args.args[0].proxy, Socks5Proxy(
                "proxy.invalid", 1080, ("private-user", "private-password"),
            ))
            self.assertEqual(operation.call_args.args[1], "!room:example.invalid")
        self.assertEqual((self.store / "crypto.db").read_bytes(), b"")
        self.assertFalse(self.database.exists())

    async def test_rejects_network_binding_when_proxy_credentials_are_missing(self) -> None:
        """Given unavailable proxy credentials; When listing devices; Then allocate no SDK/store."""
        with (patch.dict("os.environ", self.secrets.values, clear=True),
              patch("relay_engine.application.matrix_operations.list_matrix_devices",
                    side_effect=AssertionError("operator before proxy resolution")),
              self.assertRaises(ConfigurationError) as raised):
            await matrix_devices(self.selection)
        self.assertEqual(raised.exception.path, "network.proxy.username_env")

    async def test_binds_directly_when_proxy_is_omitted_or_disabled(self) -> None:
        """Given disabled auth without proxy secrets; When network operators bind; Then use None."""
        for enabled in (None, False):
            with self.subTest(enabled=enabled):
                network = parse_configuration(
                    proxy_text(enabled), builtin_registry(), {},
                ).config.network
                self.config = self.parsed.config.model_copy(update={"network": network})
                self.write_config()

                def resolve(resolver: SecretResolver, name: str) -> str:
                    return self.secrets.get(name)

                with (patch.dict("os.environ", self.secrets.values, clear=True),
                      patch.object(SecretResolver, "get", autospec=True, side_effect=resolve),
                      patch("socket.create_connection", side_effect=AssertionError("network")),
                      patch("sqlite3.connect", side_effect=AssertionError("store")),
                      patch("relay_engine.application.matrix_operations.provision_matrix_identity"
                            ) as create,
                      patch("relay_engine.application.matrix_operations.list_matrix_devices"
                            ) as devices,
                      patch("relay_engine.application.matrix_operations.trust_matrix_device"
                            ) as trust):
                    await provision_matrix(self.selection, resume=True)
                    await matrix_devices(self.selection)
                    await trust_matrix(self.selection, self.proof)

                for operation in (create, devices, trust):
                    self.assertIsNone(operation.call_args.args[0].proxy)
                    self.assertEqual(operation.call_args.args[1], "!room:example.invalid")
                self.assertTrue(set(self.secrets.lookups) <= self.secrets.values.keys())
                self.assertEqual((self.store / "crypto.db").read_bytes(), b"")

    async def test_requires_room_when_network_binding_has_no_target(self) -> None:
        """Given no target; When provisioning; Then reject before proxy credential reads."""
        selection = MatrixOperationSelection(self.config_path, self.client_id)
        with (patch.dict("os.environ", self.secrets.values, clear=True),
              self.assertRaises(ConfigurationError) as raised):
            await provision_matrix(selection)
        self.assertEqual(raised.exception.path, "target_id")

    async def test_rejects_binding_when_unrelated_enabled_plugin_cannot_use_proxy(self) -> None:
        """Given an unsupported enabled source; When network operations bind; Then fail cold."""
        self.config = self.config.model_copy(update={
            "sources": (SourceConfig(id="unused", plugin="unavailable"),),
        })
        self.write_config()
        with (patch.dict("os.environ", self.secrets.values, clear=True),
              patch("relay_engine.application.matrix_operations.list_matrix_devices",
                    side_effect=AssertionError("operator before policy validation")),
              self.assertRaises(ConfigurationError) as raised):
            await matrix_devices(self.selection)
        self.assertEqual(raised.exception.path, "sources.0.plugin")

    def test_reads_only_selected_matrix_secrets_when_proxy_is_not_configured(self) -> None:
        """Given unproxied selected Matrix; When inspecting; Then require no unrelated secrets."""
        self.config = self.parsed.config
        self.write_config()
        with (patch.dict("os.environ", self.secrets.values, clear=True),
              patch(
                  "relay_engine.application.matrix_operations.inspect_matrix_identity",
              ) as inspect):
            inspect_matrix(self.selection)
        self.assertEqual(inspect.call_args.args[0].options.crypto_store_path, str(self.store))
