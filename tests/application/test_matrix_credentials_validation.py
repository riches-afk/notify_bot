import json
import os
from unittest.mock import patch

from pydantic import JsonValue

from relay_engine.application.config_check import check_configuration
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from tests.application.matrix_credentials_fixture import ManagedMatrixCredentialsFixture


class MatrixCredentialsValidationTests(ManagedMatrixCredentialsFixture):
    def reject(self) -> ConfigurationError:
        self.write_config()
        before = sorted(self.root.rglob("*"))
        with self.assertRaises(ConfigurationError) as raised:
            check_configuration(self.config_path, environment=self.environment)
        self.assertEqual(sorted(self.root.rglob("*")), before)
        for value in (
            "private-access-token", "private-pickle-key-", "@bot:example.org",
            "https://matrix.example.org", "!room:example.org", str(self.path), str(self.crypto),
        ):
            self.assertNotIn(value, str(raised.exception))
        return raised.exception

    def test_rejects_retired_identity_when_ready_files_still_exist(self) -> None:
        # Given a confirmed deletion interrupted before YAML or credential removal.
        self.ready_files()
        with open_matrix_root(MatrixStorageLayout(self.base), exclusive=True) as root:
            root.begin_delete(MatrixDeletionBinding(
                client_id=parse_matrix_client_id(self.client_id), root_path=str(self.base),
                config_path=str(self.config_path), config_digest='0' * 64,
                edited_config_digest='0' * 64, manifest_digest='0' * 64,
            ))
        # When config check inspects the durable lifecycle before private credentials.
        with patch('relay_engine.application.matrix_credentials.read_matrix_credentials',
                   side_effect=AssertionError('retired credentials must not be read')):
            error = self.reject()
        # Then a still-Ready file cannot reactivate an identity with retirement intent.
        self.assertEqual(error.path, 'matrix_credentials')

    def test_rejects_missing_file_when_ambient_identity_is_available(self) -> None:
        # Given all five ambient names and the room name
        # When / Then
        self.assertEqual(self.reject().path, "matrix_credentials")

    def test_rejects_nonready_when_onboarding_is_incomplete(self) -> None:
        # Given
        states: tuple[dict[str, JsonValue], ...] = (
            {"phase": "login_pending", "device_id": None, "access_token": None, "room_id": None},
            {"phase": "authenticated"}, {"phase": "provisioning"}, {"phase": "verifying"},
        )
        for state in states:
            with self.subTest(phase=state["phase"]):
                self.ready_files(**state)
                # When / Then
                self.assertEqual(self.reject().path, "matrix_credentials")

    def test_rejects_state_when_schema_or_connection_metadata_is_invalid(self) -> None:
        # Given
        for field, value in (
            ("schema_version", 99), ("device_id", ""), ("user_id", "not-an-mxid"),
            ("homeserver", "http://private.example.org"), ("access_token", ""),
            ("pickle_key", "DEFAULT_KEY"), ("room_id", "not-a-room"),
        ):
            with self.subTest(field=field):
                self.ready_files(**{field: value})
                # When / Then
                self.assertEqual(self.reject().path, "matrix_credentials")

    def test_rejects_binding_when_client_target_or_store_differ(self) -> None:
        # Given
        for field, value in (
            ("client_id", "0"), ("target_id", "absent-target"),
            ("crypto_store_path", str(self.root / "other-crypto")),
            ("crypto_store_path", str(self.path)),
        ):
            with self.subTest(field=field, value=value):
                self.ready_files(**{field: value})
                # When / Then
                self.assertEqual(self.reject().path, "matrix_credentials")

    def test_rejects_alias_when_identity_or_room_references_collide(self) -> None:
        # Given
        self.ready_files()
        original = self.text
        variants = tuple(original.replace(
            "options: {}", "options: " + json.dumps({field: "MATRIX_HOMESERVER"}),
        ) for field in ("user_id_env", "device_id_env", "access_token_env", "pickle_key_env")) + (
            original.replace("MATRIX_ROOM_ID", "MATRIX_HOMESERVER"),
        )
        for index, text in enumerate(variants):
            with self.subTest(index=index):
                self.text = text
                # When / Then
                self.assertEqual(self.reject().path, "matrix_credentials")

    def test_rejects_room_when_another_matrix_target_reference_is_missing_or_invalid(self) -> None:
        # Given
        self.ready_files()
        self.text = self.text.replace(
            "routes:", f"  - id: other\n    client_id: '{self.client_id}'\n"
            "    destination: {url_env: OTHER_ROOM}\nroutes:",
        )
        for environment in ({}, {"OTHER_ROOM": "invalid-room"}):
            with self.subTest(environment=environment):
                self.environment = environment
                # When / Then
                self.assertEqual(self.reject().path, "targets.1.destination.url_env")

    def test_rejects_private_metadata_when_permissions_are_unsafe(self) -> None:
        # Given
        self.ready_files()
        lock = self.path.with_name(f".{self.path.name}.onboarding.lock")
        for path in (self.base, self.path.parent, self.crypto.parent, self.crypto,
                     self.path, lock, self.crypto / "crypto.db", self.crypto / "owner.lock"):
            with self.subTest(path=path.relative_to(self.root)):
                original_mode = path.stat().st_mode & 0o777
                path.chmod(0o755 if path.is_dir() else 0o644)
                try:
                    # When / Then
                    self.reject()
                finally:
                    path.chmod(original_mode)

    def test_rejects_private_metadata_when_ownership_is_not_effective_uid(self) -> None:
        # Given
        self.ready_files()
        # When / Then
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            self.reject()

    def test_rejects_file_when_credentials_lock_or_database_have_hardlink_aliases(self) -> None:
        # Given
        self.ready_files()
        for path in (self.path, self.path.with_name(f".{self.path.name}.onboarding.lock"),
                     self.crypto / "crypto.db", self.crypto / "owner.lock"):
            with self.subTest(path=path.name):
                alias = self.root / "hardlink"
                os.link(path, alias)
                try:
                    # When / Then
                    self.reject()
                finally:
                    alias.unlink()

    def test_rejects_paths_when_root_children_or_private_files_are_symlinks(self) -> None:
        # Given
        self.ready_files()
        for path in (self.base, self.path.parent, self.crypto.parent, self.crypto,
                      self.path, self.path.with_name(f".{self.path.name}.onboarding.lock"),
                      self.crypto / "crypto.db", self.crypto / "owner.lock"):
            with self.subTest(path=path.name):
                original = self.root / "relocated"
                path.rename(original)
                path.symlink_to(original)
                try:
                    # When / Then
                    self.reject()
                finally:
                    path.unlink()
                    original.rename(path)

    def test_rejects_metadata_when_registered_crypto_or_required_locks_are_missing(self) -> None:
        # Given
        self.ready_files()
        for path in (self.crypto / "crypto.db", self.crypto, self.crypto / "owner.lock",
                      self.path.with_name(f".{self.path.name}.onboarding.lock")):
            with self.subTest(path=path.name):
                saved = self.root / "saved"
                path.rename(saved)
                try:
                    # When / Then
                    self.assertEqual(self.reject().path, "matrix_credentials")
                finally:
                    saved.rename(path)

    def test_rejects_crypto_metadata_when_existing_sidecar_or_owner_lock_is_public(self) -> None:
        # Given
        self.ready_files()
        for name in ("owner.lock", "crypto.db-wal", "crypto.db-shm"):
            with self.subTest(name=name):
                sidecar = self.crypto / name
                sidecar.touch(mode=0o644)
                sidecar.chmod(0o644)
                try:
                    # When / Then
                    self.assertEqual(self.reject().path, "matrix_credentials")
                finally:
                    sidecar.chmod(0o600)

    def test_rejects_file_when_credentials_are_crypto_database_bytes(self) -> None:
        # Given
        self.ready_files()
        self.path.write_bytes(b"SQLite format 3\x00private-key-material")
        # When / Then
        self.assertEqual(self.reject().path, "matrix_credentials")
