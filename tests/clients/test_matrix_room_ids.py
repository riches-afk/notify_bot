from pathlib import Path
from unittest.mock import patch

from relay_engine.domain.errors import SendError
from relay_engine.domain.matrix_options import MatrixOptions
from tests.clients.matrix_fixture import MatrixFixture, request


class MatrixRoomDestinationTests(MatrixFixture):
    async def test_validates_locally_when_room_uses_either_supported_format(self) -> None:
        """Given either room format; When preflighting; Then open no SDK, store or socket."""
        rooms = ("!room:example.invalid", "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ")
        client = self.factory.create(MatrixOptions(crypto_store_path="./not-created/matrix"))
        try:
            with (
                patch("nio.AsyncClient.__init__", side_effect=AssertionError("preflight SDK")),
                patch("sqlite3.connect", side_effect=AssertionError("preflight SQLite")),
                patch("socket.socket", side_effect=AssertionError("preflight socket")),
                patch("builtins.open", side_effect=AssertionError("preflight open")),
                patch.object(Path, "stat", side_effect=AssertionError("preflight stat")),
                patch.object(Path, "mkdir", side_effect=AssertionError("preflight mkdir")),
            ):
                for room in rooms:
                    self.secrets.values["MATRIX_ROOM_ID"] = room
                    with self.subTest(room=room):
                        await client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
        finally:
            await client.aclose()

        self.assertEqual(self.sessions.calls, [])
        self.assertEqual(self.session.messages, [])
        self.assertEqual(set(self.secrets.lookups), set(self.secrets.values))

    async def test_preserves_room_when_sending_each_supported_format(self) -> None:
        """Given resolved room IDs; When sending through the facade; Then pass exact IDs onward."""
        rooms = (
            "!MiXeD._=-+~:EXAMPLE.invalid:8448", "!\u96ea:example.invalid",
            "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ",
        )

        for room in rooms:
            self.secrets.values["MATRIX_ROOM_ID"] = room
            with self.subTest(room=room):
                result = await self.client.send(request())

                self.assertEqual(result.remote_message_id, "$synthetic-event")
                self.assertEqual(self.session.messages[-1].room_id, room)

        self.assertEqual(len(self.sessions.calls), 1)

    async def test_rejects_destination_when_room_value_is_unsafe(self) -> None:
        """Given unsafe IDs; When preflighting; Then fail safely before session creation."""
        rooms = (
            "!opaque%2froom:example.invalid", "!opaque\\room:example.invalid",
            "!opaque\ud800:example.invalid", "!opaque\x80:example.invalid",
            "!" + "\u96ea" * 84 + ":hs", "!" + "A" * 42, "!" + "A" * 44,
            "!" + "A" * 43 + "=", "#alias:example.invalid",
            "https://matrix.to/#/!room:example.invalid",
        )

        for room in rooms:
            self.secrets.values["MATRIX_ROOM_ID"] = room
            with self.subTest(room=repr(room)):
                with self.assertRaises(SendError) as raised:
                    await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})

                self.assertEqual((raised.exception.category, raised.exception.code),
                                 ("permanent", "destination_invalid"))
                self.assertIsNone(raised.exception.__cause__)
                self.assertNotIn(room, str(raised.exception))
        self.assertEqual(self.sessions.calls, [])
