import os
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import TargetConfig
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture


class MatrixCredentialsValidationTests(MatrixCredentialsFixture):
    async def reject(self) -> ConfigurationError:
        self.write_config()
        before = tuple(self.root.iterdir())
        with patch.dict(os.environ, self.environment, clear=True):
            runtime = Runtime(self.config_path, matrix_credentials=self.path)
            with self.assertRaises(ConfigurationError) as raised:
                await runtime.run()
        self.assertEqual(tuple(self.root.iterdir()), before)
        for value in (*self.expected.values(), str(self.path), str(self.crypto)):
            self.assertNotIn(value, str(raised.exception))
        return raised.exception

    async def test_rejects_missing_file_when_credentials_are_requested(self) -> None:
        """Given absent credentials; When run starts; Then fail without creating state or inbox."""
        await self.reject()

    async def test_rejects_nonready_when_onboarding_is_incomplete(self) -> None:
        """Given every resumable phase; When run starts; Then no phase is accepted as ready."""
        for phase in ("login_pending", "authenticated", "provisioning", "verifying"):
            with self.subTest(phase=phase):
                self.raw_file(self.payload(phase))
                await self.reject()

    async def test_rejects_state_when_schema_or_identity_is_invalid(self) -> None:
        """Given malformed ready identity/schema; When run starts; Then reject typed file input."""
        for field, value in (("schema_version", 99), ("device_id", ""), ("user_id", "not-an-mxid")):
            with self.subTest(field=field):
                self.raw_file(self.payload("ready", **{field: value}))
                await self.reject()

    async def test_rejects_binding_when_client_target_or_store_differ(self) -> None:
        """Given another binding; When consuming ready; Then never select a fallback identity."""
        for field, value in (
            ("client_id", "another-client"), ("target_id", "absent-target"),
            ("crypto_store_path", str(self.root / "another-crypto")),
            ("crypto_store_path", str(self.path)),
        ):
            with self.subTest(field=field, value=value):
                self.raw_file(self.payload("ready", **{field: value}))
                await self.reject()

    async def test_rejects_binding_when_selected_client_is_disabled_or_not_matrix(self) -> None:
        """Given a disabled/non-Matrix client; When run starts; Then refuse its credential file."""
        original = self.config.clients[0]
        self.persist("ready")
        for update in ({"enabled": False}, {"plugin": "apprise", "options": {}}):
            with self.subTest(update=update):
                self.config = self.config.model_copy(update={
                    "clients": (original.model_copy(update=update),),
                })
                await self.reject()

    async def test_rejects_environment_when_any_credential_value_conflicts(self) -> None:
        """Given each ambient identity/secret/room conflict; When run starts; Then fail safely."""
        self.persist("ready")
        for name in self.expected:
            with self.subTest(name=name):
                self.environment[name] = "conflicting-private-value"
                await self.reject()
                del self.environment[name]

    async def test_rejects_alias_when_secret_or_room_names_have_conflicting_values(self) -> None:
        """Given aliases with distinct values; When constructing overlay; Then never overwrite."""
        self.persist("ready")
        original = self.config
        for field in ("user_id_env", "access_token_env", "pickle_key_env", "room"):
            with self.subTest(field=field):
                self.config = original
                if field == "room":
                    self.config = self.config.model_copy(update={"targets": (
                        TargetConfig(id="matrix-target", client_id="matrix-client",
                                     destination={"url_env": "OVERLAY_SERVER"}),
                    )})
                else:
                    options = {**self.config.clients[0].options, field: "OVERLAY_SERVER"}
                    self.config = self.config.model_copy(update={"clients": (
                        self.config.clients[0].model_copy(update={"options": options}),
                    )})
                await self.reject()

    async def test_validates_all_names_when_unrelated_target_secret_is_missing(self) -> None:
        """Given ready overlay but another unset name; When checking full config; Then reject it."""
        self.persist("ready")
        del self.environment["OTHER_ROOM"]

        error = await self.reject()

        self.assertEqual(error.path, "targets.0.destination.url_env")

    async def test_rejects_file_when_credentials_are_a_symlink(self) -> None:
        """Given a ready symlink; When run starts; Then preserve private-file rules."""
        self.persist("ready")
        original = self.path
        self.path = self.root / "credentials-link.json"
        self.path.symlink_to(original)

        await self.reject()

    async def test_rejects_file_when_credentials_are_crypto_database(self) -> None:
        """Given crypto.db as JSON; When run starts; Then never open or replace crypto state."""
        self.crypto.mkdir(mode=0o700)
        self.path = self.crypto / "crypto.db"
        self.path.write_bytes(b"SQLite format 3\x00private-key-material")
        self.path.chmod(0o600)

        await self.reject()
