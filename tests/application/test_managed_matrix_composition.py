import asyncio
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.delivery import open_delivery
from relay_engine.application.matrix_credentials import load_matrix_credentials
from relay_engine.application.polling import open_polling
from relay_engine.application.streaming import open_streaming
from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixStorageError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.dispatcher_fixture import turn
from tests.application.matrix_registry_wiring_fixture import (
    MatrixRegistryWiringFixture,
    matrix_preflight_guard,
)
from tests.application.polling_fixture import Reports
from tests.application.ws_supervisor_fixture import StreamReports
from tests.clients.matrix_fixture import RecordingMatrixSession, RecordingMatrixSessions


class ManagedMatrixCompositionTests(MatrixRegistryWiringFixture):
    async def test_isolates_identity_store_and_tofu_when_clients_share_references(self) -> None:
        # Given
        second_store = self.base / "crypto" / "7"
        second_store.mkdir(mode=0o700)
        (second_store / "crypto.db").touch(mode=0o600)
        (second_store / "owner.lock").touch(mode=0o600)
        second_path = self.path.with_name("7.json")
        second_path.write_bytes(self.payload(
            schema_version=2, client_id="7", target_id="second", device_id="SECOND",
            access_token="second-token", room_id="!second:example.org",
            crypto_store_path=str(second_store),
        ))
        second_path.chmod(0o600)
        second_path.with_name(".7.json.onboarding.lock").touch(mode=0o600)
        config = self.config.model_copy(update={
            "clients": (*self.config.clients, self.config.clients[0].model_copy(update={
                "id": "7",
            })),
            "targets": (*self.config.targets, self.config.targets[0].model_copy(update={
                "id": "second", "client_id": "7",
            })),
        })
        ready = (read_matrix_credentials(self.path), read_matrix_credentials(second_path))
        captured: list[tuple[MatrixOptions, MatrixConnection, RequiredMatrixRoom | None]] = []
        sessions = (RecordingMatrixSession(), RecordingMatrixSession())

        def create(options: MatrixOptions, connection: MatrixConnection, *,
                   proxy: Socks5Proxy | None = None,
                   required_matrix_room: RequiredMatrixRoom | None = None) -> MatrixSession:
            captured.append((options, connection, required_matrix_room))
            return sessions[len(captured) - 1]

        self.secrets.values = dict.fromkeys(self.secrets.values, "ambient-poison")
        # When
        with matrix_preflight_guard(), patch(
            "relay_engine.application.client_registry.create_matrix_session", new=create,
        ):
            async with open_client_runtime(config, secrets=self.secrets) as runtime:
                for client_id, target_id in ((self.client_id, "alerts"), ("7", "second")):
                    client = runtime.clients[client_id]
                    await client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
                    await client.send(self.candidate.request.model_copy(update={
                        "target_id": target_id,
                    }))

        # Then
        self.assertEqual(captured, [
            (MatrixOptions.model_validate({**config.clients[0].options,
                                           "crypto_store_path": str(self.crypto)}),
             ready[0].connection(), None),
            (MatrixOptions.model_validate({**config.clients[1].options,
                                           "crypto_store_path": str(second_store)}),
             ready[1].connection(), RequiredMatrixRoom(
                 ready[1].connection(), str(second_store), ready[1].room_id,
             )),
        ])
        self.assertEqual([session.messages[0].room_id for session in sessions],
                         [ready[0].room_id, ready[1].room_id])
        self.assertEqual(self.secrets.lookups, [])
        self.assertNotIn("crypto_store_path", config.clients[0].options)
        self.assertNotIn("crypto_store_path", config.clients[1].options)
        self.assertFalse(self.database.exists())

    async def test_blocks_root_exclusion_when_public_composition_owns_clients(self) -> None:
        # Given
        config = self.config.model_copy(update={"sources": (), "routes": ()})
        parsed = parse_configuration(config.model_dump_json(), builtin_registry(), {})
        settings = SqliteSettings(self.database)
        scopes = (
            open_client_runtime(config, secrets=self.secrets),
            open_delivery(settings, config=config, secrets=self.secrets),
            open_polling(settings, parsed=parsed, secrets=self.secrets, reporter=Reports()),
            open_streaming(settings, parsed=parsed, secrets=self.secrets, reporter=Reports(),
                           stream_reporter=StreamReports()),
        )
        for scope in scopes:
            # When
            async with scope:
                # Then
                with (self.assertRaises(MatrixStorageError) as raised,
                      open_matrix_root(MatrixStorageLayout(self.base), exclusive=True)):
                    self.fail("public composition released Matrix root")
                self.assertEqual(raised.exception.reason, "locked")

    async def test_rejects_retired_identity_when_ready_file_still_exists(self) -> None:
        # Given
        with open_matrix_root(MatrixStorageLayout(self.base), exclusive=True) as root:
            root.begin_delete(MatrixDeletionBinding(
                client_id=parse_matrix_client_id(self.client_id), root_path=str(self.base),
                config_path=str(self.config_path), config_digest="1" * 64,
                edited_config_digest="2" * 64, manifest_digest="3" * 64,
            ))
        # When / Then
        with (patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                    side_effect=AssertionError("retired Ready file read")),
              self.assertRaises(MatrixStorageError) as raised):
            async with open_client_runtime(self.config, secrets=self.secrets):
                self.fail("retired identity constructed")
        self.assertEqual(raised.exception.reason, "retired")

    async def test_retains_root_when_direct_client_cleanup_is_repeatedly_cancelled(self) -> None:
        # Given
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixClient.aclose

        async def close(client: MatrixClient) -> None:
            entered.set()
            await release.wait()
            await original(client)

        async def exercise() -> None:
            async with open_client_runtime(self.config, secrets=self.secrets):
                return

        # When
        with patch.object(MatrixClient, "aclose", close):
            closing = asyncio.create_task(exercise())
            await asyncio.wait_for(entered.wait(), 5)
            try:
                for _ in range(3):
                    closing.cancel()
                    await turn()
                    # Then
                    with (self.assertRaises(MatrixStorageError),
                          open_matrix_root(MatrixStorageLayout(self.base), exclusive=True)):
                        self.fail("root released before direct Client drain")
                self.assertFalse(closing.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await closing

    async def test_keeps_custom_execution_when_managed_matrix_factory_is_supplied(self) -> None:
        # Given
        sessions = RecordingMatrixSessions()
        registry = Registry()
        registry.register("clients", "matrix_e2ee", MatrixClientFactory(self.secrets, sessions))
        # When
        with matrix_preflight_guard(), patch(
            "relay_engine.application.client_registry.create_matrix_session",
            side_effect=AssertionError("custom factory was replaced"),
        ):
            async with open_client_runtime(
                self.config, secrets=self.secrets, registry=registry,
            ) as runtime:
                client = runtime.clients[self.client_id]
                await client.send(self.candidate.request)
        # Then
        self.assertEqual(len(sessions.calls), 1)
        self.assertEqual(sessions.session.messages[0].room_id,
                         self.secrets.values["MATRIX_ROOM_ID"])
        self.assertEqual(sessions.session.closes, 1)

    async def test_preflights_private_options_when_public_composition_enters(self) -> None:
        # Given
        config = self.config.model_copy(update={"sources": (), "routes": ()})
        parsed = parse_configuration(config.model_dump_json(), builtin_registry(), {})
        contexts = load_matrix_credentials(config)
        context, = contexts.values()
        settings = SqliteSettings(self.database)
        failure = ConfigurationError("synthetic", "factory preflight failed")
        for supplied in (None, contexts):
            scopes = (
                open_delivery(settings, config=parsed.config, secrets=self.secrets,
                              matrix_contexts=supplied),
                open_polling(settings, parsed=parsed, secrets=self.secrets, reporter=Reports(),
                             matrix_contexts=supplied),
                open_streaming(settings, parsed=parsed, secrets=self.secrets, reporter=Reports(),
                               stream_reporter=StreamReports(), matrix_contexts=supplied),
            )
            for scope in scopes:
                # When
                with (
                    self.subTest(scope=scope, supplied=supplied is not None),
                    matrix_preflight_guard(),
                    patch("relay_engine.application.client_runtime.load_matrix_credentials",
                          wraps=load_matrix_credentials) as loader,
                    patch.object(MatrixClientFactory, "create", side_effect=failure) as factory,
                    self.assertRaises(ConfigurationError) as raised,
                ):
                    async with scope:
                        self.fail("failed factory reached SQLite")
                # Then
                self.assertIs(raised.exception, failure)
                factory.assert_called_once_with(context.options)
                self.assertEqual(loader.call_count, 1 if supplied is None else 0)
        self.assertFalse(self.database.exists())
