import os
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.config_check import check_configuration
from relay_engine.application.runtime import Runtime
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture
from tests.unit.matrix_config_fixture import NamesOnlyEnvironment


class MatrixCredentialsRuntimeTests(MatrixCredentialsFixture):
    async def test_consumes_ready_when_matrix_environment_is_unset(self) -> None:
        """Given ready file only; When running a real session; Then retain secrets and snapshot."""
        self.persist("ready")
        self.write_config()
        expected_snapshot = parse_configuration(
            self.config.model_dump_json(), builtin_registry(),
            {**self.expected, **self.environment},
        ).snapshot
        credentials_before = self.path.read_bytes()
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.dict("sys.modules", {
                "nio": None, "relay_engine.infrastructure.matrix_state": None,
            }),
        ):
            ambient_before = dict(os.environ)

            await self.drive(Runtime(
                self.config_path, matrix_credentials=self.path, session_factory=self.factory,
            ))

            self.assertEqual(dict(os.environ), ambient_before)
        self.assertEqual(self.values, {**self.expected, **self.environment})
        self.assertEqual(self.connection, read_matrix_credentials(self.path).connection())
        assert self.received is not None
        self.assertEqual(self.received.snapshot, expected_snapshot)
        self.assertEqual(self.received.config.clients[0].options["crypto_store_path"],
                         str(self.crypto))
        with closing(sqlite3.connect(self.root / "inbox.db")) as connection:
            rows = connection.execute(
                "SELECT config_hash, rules_json FROM routing_snapshots",
            ).fetchall()
        self.assertEqual(rows, [(expected_snapshot.config_hash, expected_snapshot.rules_json)])
        self.assertEqual(self.path.read_bytes(), credentials_before)
        self.assertFalse(self.crypto.exists())
        for value in self.expected.values():
            self.assertNotIn(value, expected_snapshot.rules_json)

    async def test_accepts_environment_when_ambient_values_match_ready(self) -> None:
        """Given matching ambient values; When using the overlay; Then preserve normal startup."""
        self.persist("ready")
        self.write_config()
        with patch.dict(os.environ, {**self.environment, **self.expected}, clear=True):
            await self.drive(Runtime(
                self.config_path, matrix_credentials=self.path, session_factory=self.factory,
            ))

        self.assertEqual(self.values, {**self.environment, **self.expected})

    async def test_normalizes_store_when_config_uses_relative_dot_segments(self) -> None:
        """Given equivalent relative path; When binding ready; Then keep the configured store."""
        self.persist("ready")
        path = str(self.crypto.relative_to(Path.cwd()))
        options = {**self.config.clients[0].options, "crypto_store_path": f"./{path}/../matrix"}
        self.config = self.config.model_copy(update={"clients": (
            self.config.clients[0].model_copy(update={"options": options}),
        )})
        self.write_config()
        with patch.dict(os.environ, self.environment, clear=True):
            await self.drive(Runtime(
                self.config_path, matrix_credentials=self.path, session_factory=self.factory,
            ))

        assert self.received is not None
        self.assertEqual(self.received.config.clients[0].options["crypto_store_path"],
                         options["crypto_store_path"])

    async def test_keeps_env_only_when_no_credential_flag_is_supplied(self) -> None:
        """Given environment-only operation; When running; Then never read onboarding files."""
        self.write_config()
        with (
            patch.dict(os.environ, {**self.environment, **self.expected}, clear=True),
            patch("relay_engine.infrastructure.matrix_onboarding_files.read_matrix_credentials",
                  side_effect=AssertionError("credential read")) as reader,
            patch("relay_engine.application.runtime.check_configuration",
                  wraps=check_configuration) as checked,
        ):
            await self.drive(Runtime(self.config_path, session_factory=self.factory))

        checked.assert_called_once_with(self.config_path)
        reader.assert_not_called()
        self.assertEqual(self.values, {**self.environment, **self.expected})

    async def test_checks_names_only_when_config_check_has_no_overlay(self) -> None:
        """Given names-only mapping and unreadable credentials; When checking; Then read neither."""
        self.write_config()
        environment = NamesOnlyEnvironment(frozenset((*self.expected, *self.environment)))
        with (
            patch("os.environ", environment),
            patch("relay_engine.infrastructure.matrix_onboarding_files.read_matrix_credentials",
                  side_effect=AssertionError("credential read")) as reader,
        ):
            parsed = check_configuration(self.config_path)

        reader.assert_not_called()
        self.assertEqual(parsed.config.targets[1].id, "matrix-target")
