import asyncio
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.delivery import open_delivery
from relay_engine.application.matrix_credentials import load_matrix_credentials
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.domain.errors import SendError
from relay_engine.domain.matrix import MatrixConnection, MatrixMessage
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.matrix_registry_wiring_fixture import (
    MatrixRegistryWiringFixture,
    matrix_preflight_guard,
)
from tests.clients.matrix_fixture import RecordingMatrixSessions


class MatrixClientRuntimeTests(MatrixRegistryWiringFixture):
    async def test_keeps_default_runtime_cold_when_matrix_store_is_missing(self) -> None:
        """Given blocked SDK/I/O; When entering and validating defaults; Then stay cold."""
        process = await asyncio.to_thread(subprocess.run, [sys.executable, "-c",
            "from tests.application.matrix_registry_wiring_fixture import "
            "cold_matrix_runtime_probe; cold_matrix_runtime_probe()"],
            capture_output=True, text=True, check=False, timeout=10, env={"PYTHONPATH": "src:."})

        self.assertEqual(process.returncode, 0, process.stderr)

    async def test_constructs_session_when_default_bound_client_first_sends(self) -> None:
        """Given a test session port; When defaults send; Then bind only at send entry."""
        sessions = RecordingMatrixSessions()
        with (matrix_preflight_guard(), patch(
            "relay_engine.application.client_registry.create_matrix_session", new=sessions,
        )):
            async with open_client_runtime(self.config, secrets=self.secrets) as runtime:
                client = await runtime.bindings.validate_candidate(self.candidate, self.snapshot)
                self.assertEqual(sessions.calls, [])

                result = await client.send(self.candidate.request)

        self.assertEqual(result.remote_message_id, "$synthetic-event")
        self.assertEqual(sessions.calls, [(MatrixOptions.model_validate(
            {**self.config.clients[0].options, "crypto_store_path": str(self.crypto)},
        ), MatrixConnection(
            homeserver=self.secrets.values["MATRIX_HOMESERVER"],
            user_id=self.secrets.values["MATRIX_USER_ID"],
            device_id=self.secrets.values["MATRIX_DEVICE_ID"],
            access_token=self.secrets.values["MATRIX_ACCESS_TOKEN"],
            pickle_key=self.secrets.values["MATRIX_PICKLE_KEY"],
        ))])
        self.assertEqual(sessions.session.messages, [MatrixMessage(
            "!room:example.invalid", "synthetic",
            "relay-" + sha256(self.candidate.request.delivery_id.encode()).hexdigest(),
        )])
        self.assertEqual(sessions.session.closes, 1)
        self.assertTrue(self.store.exists())
        self.assertFalse(self.database.exists())

    async def test_uses_real_nio_session_when_first_send_has_invalid_crypto_state(self) -> None:
        """Given invalid crypto state; When defaults first send; Then Nio fails before HTTP."""
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network")):
            async with open_client_runtime(self.config, secrets=self.secrets) as runtime:
                client = await runtime.bindings.validate_candidate(self.candidate, self.snapshot)

                with self.assertRaises(SendError) as raised:
                    await client.send(self.candidate.request)

                from relay_engine.clients.matrix_e2ee import MatrixClient
                from relay_engine.infrastructure.matrix_session import NioMatrixSession

                assert isinstance(client, MatrixClient)
                self.assertIsInstance(client._session, NioMatrixSession)
        self.assertEqual((raised.exception.category, raised.exception.code),
                         ("permanent", "send_permanent"))
        self.assertTrue(self.store.exists())
        self.assertFalse(self.database.exists())

    async def test_rejects_before_inbox_when_matrix_room_is_invalid(self) -> None:
        """Given an invalid room secret; When opening delivery; Then reject before SQLite or SDK."""
        contexts = load_matrix_credentials(self.config)
        client_id = parse_matrix_client_id(self.client_id)
        self.secrets.values["MATRIX_ROOM_ID"] = "#alias:example.invalid"
        with matrix_preflight_guard(), self.assertRaises(SendError) as raised:
            async with open_delivery(
                SqliteSettings(self.database), config=self.config, secrets=self.secrets,
                matrix_contexts={client_id: replace(contexts[client_id], secrets=self.secrets)},
            ):
                self.fail("invalid room reached inbox")

        self.assertEqual(raised.exception.code, "destination_invalid")
        self.assertFalse(self.database.exists())

    async def test_requires_executable_factory_when_registry_is_supplied(self) -> None:
        """Given supplied registries; When Matrix is missing/schema-only; Then never fallback."""
        for registry, code in ((Registry(), "client_unavailable"),
                               (builtin_registry(), "client_incompatible")):
            with (self.subTest(code=code), matrix_preflight_guard(),
                  self.assertRaises(SendError) as raised):
                async with open_client_runtime(
                    self.config, secrets=self.secrets, registry=registry,
                ):
                    self.fail("supplied registry must provide Matrix execution")

            self.assertEqual(raised.exception.code, code)

    async def test_requires_apprise_when_supplied_registry_only_contains_matrix(self) -> None:
        """Given Matrix-only bindings and enabled Apprise; When opening all; Then require both."""
        registry = Registry()
        registry.register("clients", "matrix_e2ee", MatrixClientFactory(
            self.secrets, RecordingMatrixSessions(),
        ))
        from relay_engine.infrastructure.config_schema import ClientConfig

        config = self.config.model_copy(update={"clients": (*self.config.clients, ClientConfig(
            id="other", plugin="apprise",
        ))})

        with matrix_preflight_guard(), self.assertRaises(SendError) as raised:
            async with open_client_runtime(config, secrets=self.secrets, registry=registry):
                self.fail("supplied registry must provide Apprise execution")

        self.assertEqual(raised.exception.code, "client_unavailable")
