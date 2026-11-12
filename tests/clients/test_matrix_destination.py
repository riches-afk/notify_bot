from pathlib import Path
from unittest.mock import patch

from relay_engine.contracts.client import Client
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.errors import SendError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import JsonValue
from tests.clients.matrix_fixture import MatrixFixture, request


class MatrixDestinationTests(MatrixFixture):
    async def test_remains_inert_when_factory_creates_and_closes_unused_client(self) -> None:
        """Given the real factory surface; When closing unused; Then resolve and open nothing."""
        self.assertIsInstance(self.client, Client)

        await self.client.aclose()

        self.assertEqual(self.secrets.lookups, [])
        self.assertEqual(self.sessions.calls, [])
        self.assertEqual(self.session.closes, 0)

    async def test_is_text_only_when_factory_exposes_capabilities(self) -> None:
        """Given a factory; When examining its handle; Then advertise serial text-only sends."""
        self.assertEqual(self.factory.capabilities.accepted_content_kinds, frozenset({"text"}))
        self.assertEqual(self.client.capabilities.content_kinds, frozenset({"text"}))
        self.assertFalse(self.client.capabilities.supports_reply)
        self.assertEqual(self.client.execution_policy, ClientExecutionPolicy(30, 1))

    async def test_validates_locally_when_store_path_does_not_exist(self) -> None:
        """Given a missing store; When validating locally; Then perform no file/session access."""
        client = self.factory.create(MatrixOptions(crypto_store_path="./not-created/matrix"))

        with (
            patch("builtins.open", side_effect=AssertionError("preflight open")),
            patch.object(Path, "stat", side_effect=AssertionError("preflight stat")),
            patch.object(Path, "mkdir", side_effect=AssertionError("preflight mkdir")),
        ):
            await client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
            await client.aclose()

        self.assertEqual(set(self.secrets.lookups), set(self.secrets.values))
        self.assertEqual(self.sessions.calls, [])

    async def test_rejects_destination_when_reference_wire_is_invalid(self) -> None:
        """Given malformed reference shapes; When validating; Then keep url_env as the only key."""
        destinations: tuple[dict[str, JsonValue], ...] = (
            {}, {"room_id_env": "MATRIX_ROOM_ID"}, {"url_env": ""}, {"url_env": "BAD NAME"},
            {"url_env": 7}, {"url_env": "9BAD"}, {"url_env": "!room:example.invalid"},
            {"url_env": "MATRIX_ROOM_ID", "room_id": "!room:example.invalid"},
        )
        for destination in destinations:
            with self.subTest(destination=destination), self.assertRaises(SendError) as raised:
                await self.client.validate_destination(destination)
            self.assertEqual(raised.exception.code, "destination_invalid")
        self.assertEqual(self.secrets.lookups, [])
        self.assertEqual(self.sessions.calls, [])

    async def test_rejects_room_when_resolved_value_is_alias_url_or_malformed(self) -> None:
        """Given invalid resolved rooms; When validating; Then reject without opening a session."""
        for value in ("#alias:server", "https://matrix.invalid", "!room", "!room:server/path"):
            self.secrets.values["MATRIX_ROOM_ID"] = value

            with self.subTest(value=value), self.assertRaises(SendError) as raised:
                await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})

            self.assertEqual((raised.exception.category, raised.exception.code),
                             ("permanent", "destination_invalid"))
        self.assertEqual(self.sessions.calls, [])

    async def test_maps_missing_secret_when_any_relevant_reference_is_absent(self) -> None:
        """Given one absent secret; When validating; Then emit only safe secret_missing errors."""
        for name in tuple(self.secrets.values):
            value = self.secrets.values.pop(name)
            try:
                with self.subTest(name=name), self.assertRaises(SendError) as raised:
                    await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
                self.assertEqual((raised.exception.category, raised.exception.code),
                                 ("permanent", "secret_missing"))
                self.assertNotIn("private", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
            finally:
                self.secrets.values[name] = value
        self.assertEqual(self.sessions.calls, [])

    async def test_maps_invalid_connection_when_local_secret_value_is_invalid(self) -> None:
        """Given invalid connection values; When sending; Then reject before session open."""
        self.secrets.values["MATRIX_HOMESERVER"] = "http://private-marker.invalid"

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual((raised.exception.category, raised.exception.code),
                         ("permanent", "client_incompatible"))
        self.assertNotIn("private-marker", str(raised.exception))
        self.assertEqual(self.sessions.calls, [])

    async def test_rejects_changed_connection_when_preflight_pinned_identity(self) -> None:
        """Given a pinned connection; When identity/key changes; Then never reuse stale settings."""
        await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
        for name in (
            "MATRIX_HOMESERVER", "MATRIX_USER_ID", "MATRIX_DEVICE_ID", "MATRIX_ACCESS_TOKEN",
            "MATRIX_PICKLE_KEY",
        ):
            original = self.secrets.values[name]
            self.secrets.values[name] = original + "changed"
            try:
                with self.subTest(name=name), self.assertRaises(SendError) as raised:
                    await self.client.send(request())
                self.assertEqual(raised.exception.code, "client_incompatible")
            finally:
                self.secrets.values[name] = original
        self.assertEqual(self.sessions.calls, [])

    async def test_resolves_current_room_when_destination_changes_after_validation(self) -> None:
        """Given local preflight; When room secret changes; Then send only to the current room."""
        await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
        self.secrets.values["MATRIX_ROOM_ID"] = "!other:example.invalid"

        await self.client.send(request())

        self.assertEqual(self.session.messages[0].room_id, "!other:example.invalid")

    async def test_resolves_overrides_when_connection_env_names_are_custom(self) -> None:
        """Given distinct override references; When sending; Then use them rather than defaults."""
        self.secrets.values.update({
            "CUSTOM_HS": "https://custom.invalid", "CUSTOM_USER": "@custom:custom.invalid",
            "CUSTOM_DEVICE": "CUSTOM_DEVICE", "CUSTOM_TOKEN": "custom-private-token",
            "CUSTOM_PICKLE": "custom-pickle-key-0123456789-ABCDEF",
        })
        client = self.factory.create(MatrixOptions(
            homeserver_env="CUSTOM_HS", user_id_env="CUSTOM_USER", device_id_env="CUSTOM_DEVICE",
            access_token_env="CUSTOM_TOKEN", pickle_key_env="CUSTOM_PICKLE",
        ))
        try:
            await client.send(request())
        finally:
            await client.aclose()

        connection = self.sessions.calls[0][1]
        self.assertEqual(connection.homeserver, "https://custom.invalid")
        self.assertEqual(connection.user_id, "@custom:custom.invalid")
        self.assertEqual(connection.device_id, "CUSTOM_DEVICE")
        self.assertEqual(connection.access_token, "custom-private-token")
        self.assertEqual(connection.pickle_key, "custom-pickle-key-0123456789-ABCDEF")
