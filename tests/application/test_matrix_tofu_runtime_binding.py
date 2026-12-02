import os
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from relay_engine.application.matrix_credentials import (
    load_matrix_credentials,
)
from relay_engine.application.matrix_runtime import create_matrix_session
from relay_engine.application.runtime import Runtime
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture


class MatrixTofuCredentialsBindingTests(MatrixCredentialsFixture):
    def setUp(self) -> None:
        super().setUp()
        self.crypto.mkdir(mode=0o700, parents=True)
        self.crypto.parent.chmod(0o700)
        (self.crypto / "crypto.db").touch(mode=0o600)

    def test_preserves_private_intent_when_loading_each_credential_version_once(self) -> None:
        """Given either ready version; When loading once; Then keep v2 intent private."""
        self.write_config()
        for version in (1, 2):
            self.raw_file(self.payload("ready", schema_version=version))
            with (
                self.subTest(version=version), patch.dict(os.environ, self.environment, clear=True),
                patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                      wraps=read_matrix_credentials) as reader,
            ):
                context = load_matrix_credentials(self.config)[
                    parse_matrix_client_id(self.config.clients[0].id)
                ]

                reader.assert_called_once_with(self.path)
                self.assertEqual({name: context.secrets.get(name) for name in self.expected},
                                 self.expected)
                self.assertEqual(context.options.crypto_store_path, str(self.crypto))
                self.assertEqual(dict(os.environ), self.environment)
            if version == 1:
                self.assertIsNone(context.required_room)
            else:
                ready = read_matrix_credentials(self.path)
                self.assertEqual(context.required_room, RequiredMatrixRoom(
                    ready.connection(), str(self.crypto), ready.room_id,
                ))
                self.assertEqual(repr(context.required_room), "RequiredMatrixRoom()")
            self.assertEqual(repr(context), "MatrixCredentialsContext()")

    async def test_remains_cold_when_default_runtime_binds_v2_before_any_send(self) -> None:
        """Given no SDK/store; When the default v2 Runtime starts; Then only inbox state opens."""
        self.write_config()
        self.raw_file(self.payload("ready", schema_version=2))
        before = self.path.read_bytes()
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.dict("sys.modules", dict.fromkeys((
                "nio", "vodozemac", "peewee", "aiohttp",
                "relay_engine.infrastructure.matrix_session",
                "relay_engine.infrastructure.matrix_state",
            ))),
            patch("relay_engine.application.streaming.ApsPollingScheduler",
                  return_value=self.scheduler),
            patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                  wraps=read_matrix_credentials) as reader,
        ):
            await self.drive(Runtime(self.config_path))

        reader.assert_called_once_with(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.crypto.exists())


class MatrixTofuSessionBindingTests(TestCase):
    def setUp(self) -> None:
        self.options = MatrixOptions(crypto_store_path="runtime/crypto-scope")
        self.connection = MatrixConnection(
            "https://matrix.example.invalid", "@bot:example.invalid", "BOT", "private-token",
            "private-pickle-key-" * 3,
        )
        self.required = RequiredMatrixRoom(
            self.connection, os.path.abspath(self.options.crypto_store_path),
            "!room:example.invalid",
        )

    def test_preserves_nio_call_shapes_when_no_requirement_is_bound(self) -> None:
        """Given manual operation; When constructing direct/proxy sessions; Then add no keywords."""
        with patch("relay_engine.infrastructure.matrix_session.NioMatrixSession") as constructor:
            create_matrix_session(self.options, self.connection)
            constructor.assert_called_once_with(self.options, self.connection)
            constructor.reset_mock()
            proxy = Socks5Proxy("proxy.invalid", 1080)
            create_matrix_session(self.options, self.connection, proxy=proxy)
            constructor.assert_called_once_with(self.options, self.connection, proxy=proxy)

    def test_binds_room_when_connection_and_normalized_store_match(self) -> None:
        """Given equivalent store spelling; When the connection matches; Then require its room."""
        options = self.options.model_copy(update={
            "crypto_store_path": "./runtime/ignored/../crypto-scope",
        })
        for proxy in (None, Socks5Proxy("proxy.invalid", 1080)):
            with self.subTest(proxy=proxy), patch(
                "relay_engine.infrastructure.matrix_session.NioMatrixSession",
            ) as constructor:
                create_matrix_session(options, self.connection, proxy=proxy,
                                      required_matrix_room=self.required)

                if proxy is None:
                    constructor.assert_called_once_with(options, self.connection,
                                                        required_room=self.required.room_id)
                else:
                    constructor.assert_called_once_with(options, self.connection, proxy=proxy,
                                                        required_room=self.required.room_id)

    def test_keeps_manual_policy_when_any_connection_or_store_binding_differs(self) -> None:
        """Given another binding; When constructing its session; Then never inherit v2 policy."""
        connections = (
            replace(self.connection, homeserver="https://other.example.invalid"),
            replace(self.connection, user_id="@other:example.invalid"),
            replace(self.connection, device_id="OTHER"),
            replace(self.connection, access_token="other-token"),
            replace(self.connection, pickle_key="another-private-pickle-key-" * 2),
        )
        bindings = tuple((self.options, connection) for connection in connections) + ((
            self.options.model_copy(update={"crypto_store_path": "runtime/other-crypto"}),
            self.connection,
        ),)
        for options, connection in bindings:
            with self.subTest(options=options, connection=connection), patch(
                "relay_engine.infrastructure.matrix_session.NioMatrixSession",
            ) as constructor:
                create_matrix_session(options, connection, required_matrix_room=self.required)

                constructor.assert_called_once_with(options, connection)
