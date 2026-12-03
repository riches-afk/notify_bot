from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.matrix_operations import (
    inspect_matrix,
    matrix_devices,
    provision_matrix,
    trust_matrix,
    untrust_matrix,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_operations import (
    MatrixDeviceReport,
    MatrixDevicesReport,
    MatrixIdentityReport,
    MatrixOperationSelection,
    MatrixTrustProof,
)
from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    MatrixConfig,
    NetworkConfig,
    ProxyConfig,
    RelayConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.matrix_store_api import OlmDevice


class MatrixManagedOperationsTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="matrix-managed-operations-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "managed"
        self.base.mkdir(mode=0o700)
        with open_matrix_root(MatrixStorageLayout(self.base)) as root:
            root.check()
        self.client_id = "18446744073709551615"
        self.crypto = self.base / "crypto" / self.client_id
        self.path = self.base / "credential" / f"{self.client_id}.json"
        self.config_path = self.root / "relay.json"
        self.ready = MatrixReady(
            schema_version=1, client_id=self.client_id, target_id="human-room",
            homeserver="https://matrix.example.org", user_id="@bot:example.org",
            device_id="ENGINE", access_token="private-ready-token",
            pickle_key="private-ready-pickle-key-" * 3, room_id="!room:example.org",
            crypto_store_path=str(self.crypto),
        )
        with create_matrix_state(self.ready.connection(), self.crypto) as state:
            identity = state.identity
            self.identity = MatrixIdentityReport(
                identity.user_id, identity.device_id, identity.ed25519, identity.curve25519,
                "unshared",
            )
        self.path.write_text(self.ready.model_dump_json(), encoding="utf-8")
        self.path.chmod(0o600)
        self.path.with_name(f".{self.path.name}.onboarding.lock").touch(mode=0o600)
        self.config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(self.root / "inbox.db")),
            matrix=MatrixConfig(base_path=str(self.base)),
            clients=(ClientConfig(id=self.client_id, plugin="matrix_e2ee"),
                     ClientConfig(id="0", plugin="matrix_e2ee")),
            targets=(TargetConfig(id="human-room", client_id=self.client_id,
                                  destination={"url_env": "READY_ROOM"}),
                     TargetConfig(id="unrelated-room", client_id="0",
                                  destination={"url_env": "READY_ROOM"})),
        )
        self.config_path.write_text(self.config.model_dump_json(), encoding="utf-8")
        self.selection = MatrixOperationSelection(self.config_path, self.client_id, "human-room")
        self.proof = MatrixTrustProof("@peer:example.org", "PEER", "ed25519", "curve25519")

    def test_inspects_identity_when_ready_is_the_only_private_connection(self) -> None:
        # Given
        config = self.config.model_copy(update={
            "network": NetworkConfig(proxy=ProxyConfig(
                enabled=True, url="socks5://proxy.invalid:1080",
                username_env="PROXY_USER", password_env="PROXY_PASSWORD",
            )),
            "sources": (SourceConfig(id="unused", plugin="unavailable"),),
        })
        self.config_path.write_text(config.model_dump_json(), encoding="utf-8")
        selection = MatrixOperationSelection(self.config_path, self.client_id)
        # When
        with (patch.dict("os.environ", {}, clear=True),
              patch("socket.socket.connect", side_effect=AssertionError("offline network"))):
            report = inspect_matrix(selection)
        # Then
        self.assertEqual(report, self.identity)

    def test_revokes_pin_when_ready_supplies_existing_crypto_without_environment(self) -> None:
        # Given
        device = OlmDevice(self.proof.user_id, self.proof.device_id, {
            "ed25519": self.proof.ed25519, "curve25519": self.proof.curve25519,
        })
        with open_matrix_state(self.ready.connection(), self.crypto) as state:
            state.attach_store().pin_device(device)
        selection = MatrixOperationSelection(self.config_path, self.client_id)
        # When
        with (patch.dict("os.environ", {}, clear=True),
              patch("socket.socket.connect", side_effect=AssertionError("offline network"))):
            untrust_matrix(selection, self.proof.user_id, self.proof.device_id)
        # Then
        with open_matrix_state(self.ready.connection(), self.crypto) as state:
            pin = state.attach_store().read_pin(self.proof.user_id, self.proof.device_id)
            assert pin is not None
            self.assertTrue(pin.revoked)

    async def test_binds_selected_ready_when_online_operations_have_conflicting_environment(
        self,
    ) -> None:
        # Given
        config = self.config.model_copy(update={"network": NetworkConfig(proxy=ProxyConfig(
            enabled=True, url="socks5://proxy.invalid:1080",
            username_env="MATRIX_ACCESS_TOKEN", password_env="PROXY_PASSWORD",
        ))})
        self.config_path.write_text(config.model_dump_json(), encoding="utf-8")
        environment = {
            "MATRIX_HOMESERVER": "https://ambient.example.org",
            "MATRIX_USER_ID": "@other:example.org",
            "MATRIX_DEVICE_ID": "AMBIENT", "MATRIX_ACCESS_TOKEN": "ambient-proxy-user",
            "MATRIX_PICKLE_KEY": "ambient-pickle-key-" * 3, "READY_ROOM": "!ambient:example.org",
            "PROXY_PASSWORD": "ambient-proxy-password",
        }
        observed: list[tuple[MatrixOperatorSettings, str]] = []

        async def provision(
            settings: MatrixOperatorSettings, room: str, *, resume: bool = False,
        ) -> MatrixIdentityReport:
            self.assertTrue(resume)
            observed.append((settings, room))
            return self.identity

        async def devices(settings: MatrixOperatorSettings, room: str) -> MatrixDevicesReport:
            observed.append((settings, room))
            return MatrixDevicesReport(())

        async def trust(
            settings: MatrixOperatorSettings, room: str, proof: MatrixTrustProof,
        ) -> MatrixDeviceReport:
            self.assertEqual(proof, self.proof)
            observed.append((settings, room))
            return MatrixDeviceReport(
                proof.user_id, proof.device_id, proof.ed25519, proof.curve25519,
                "active", "verified", True,
            )

        # When
        with (patch.dict("os.environ", environment, clear=True),
              patch("relay_engine.application.matrix_operations.provision_matrix_identity",
                    side_effect=provision),
              patch("relay_engine.application.matrix_operations.list_matrix_devices",
                    side_effect=devices),
              patch("relay_engine.application.matrix_operations.trust_matrix_device",
                    side_effect=trust)):
            await provision_matrix(self.selection, resume=True)
            await matrix_devices(self.selection)
            await trust_matrix(self.selection, self.proof)
        # Then
        self.assertEqual(len(observed), 3)
        for settings, room in observed:
            self.assertEqual(settings.connection, self.ready.connection())
            self.assertEqual(settings.options.crypto_store_path, str(self.crypto))
            self.assertEqual(room, self.ready.room_id)
            self.assertEqual(settings.proxy, Socks5Proxy(
                "proxy.invalid", 1080, ("ambient-proxy-user", "ambient-proxy-password"),
            ))

    async def test_rejects_connection_when_ready_file_is_unavailable_or_not_ready(self) -> None:
        # Given
        environment = {
            "MATRIX_HOMESERVER": self.ready.homeserver, "MATRIX_USER_ID": self.ready.user_id,
            "MATRIX_DEVICE_ID": self.ready.device_id,
            "MATRIX_ACCESS_TOKEN": self.ready.access_token,
            "MATRIX_PICKLE_KEY": self.ready.pickle_key, "READY_ROOM": self.ready.room_id,
        }
        for raw in ("", self.ready.model_dump_json().replace('"ready"', '"verifying"')):
            self.path.write_text(raw, encoding="utf-8")
            # When / Then
            with self.subTest(raw=bool(raw)):
                with (patch.dict("os.environ", environment, clear=True),
                      patch("relay_engine.application.matrix_operations.list_matrix_devices",
                            side_effect=AssertionError("operator before Ready validation")),
                      self.assertRaises(ConfigurationError) as raised):
                    await matrix_devices(self.selection)
                self.assertEqual(raised.exception.path, "matrix_credentials")

    async def test_rejects_provision_when_registered_crypto_is_missing(self) -> None:
        # Given
        (self.crypto / "crypto.db").unlink()
        # When / Then
        with (patch.dict("os.environ", {
                  "MATRIX_HOMESERVER": self.ready.homeserver, "MATRIX_USER_ID": self.ready.user_id,
                  "MATRIX_DEVICE_ID": self.ready.device_id,
                  "MATRIX_ACCESS_TOKEN": self.ready.access_token,
                  "MATRIX_PICKLE_KEY": self.ready.pickle_key, "READY_ROOM": self.ready.room_id,
              }, clear=True),
              patch("relay_engine.application.matrix_operations.provision_matrix_identity",
                    side_effect=AssertionError("operator before crypto validation")),
              self.assertRaises(ConfigurationError) as raised):
            await provision_matrix(self.selection)
        self.assertEqual(raised.exception.path, "matrix_credentials")
