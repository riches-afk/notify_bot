from base64 import urlsafe_b64encode
from hashlib import sha256
from unittest import TestCase

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix import MatrixMessage, require_room_id


class MatrixRoomIdTests(TestCase):
    def test_accepts_room_when_id_is_a_domainless_sha256_hash(self) -> None:
        """Given v12 hashes; When validating locally; Then preserve the opaque ID exactly."""
        rooms = (
            "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ",
            "!" + urlsafe_b64encode(bytes(range(32))).decode("ascii").rstrip("="),
            "!" + urlsafe_b64encode(b"\xff" * 32).decode("ascii").rstrip("="),
            "!" + urlsafe_b64encode(sha256(b"synthetic create event").digest())
            .decode("ascii").rstrip("="),
        )

        for room in rooms:
            with self.subTest(room=room):
                validated = require_room_id(room)

                self.assertEqual(validated, room)

    def test_preserves_room_when_legacy_localpart_and_server_are_safe(self) -> None:
        """Given existing opaque localparts; When validating; Then never normalize identity."""
        rooms = (
            "!room:example.invalid", "!MiXeD._=-+~:EXAMPLE.invalid:8448",
            "!opaque:127.0.0.1:1", "!opaque:[::1]", "!opaque:[2001:db8::1]:65535",
            "!\u96ea:example.invalid", "!\U0001f680:example.invalid",
            "!e\u0301:example.invalid", "!\u00e9:example.invalid",
            "!..:example.invalid", "!opaque'&=@:example.invalid",
        )

        for room in rooms:
            with self.subTest(room=room):
                validated = require_room_id(room)

                self.assertEqual(validated, room)

    def test_preserves_message_when_either_room_id_format_is_supplied(self) -> None:
        """Given either room format; When constructing a message; Then reuse domain validation."""
        for room in ("!room:example.invalid", "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ"):
            with self.subTest(room=room):
                message = MatrixMessage(room, "body", "relay-transaction")

                self.assertEqual(message.room_id, room)

    def test_accepts_room_when_legacy_utf8_length_is_exactly_255_bytes(self) -> None:
        """Given ASCII and multibyte limits; When validating; Then count all UTF-8 bytes."""
        for room in ("!" + "a" * 251 + ":hs", "!" + "\u96ea" * 83 + "ab:hs"):
            with self.subTest(room=room):
                validated = require_room_id(room)

                self.assertEqual(validated, room)

    def test_rejects_room_when_legacy_utf8_length_exceeds_255_bytes(self) -> None:
        """Given overlong IDs; When validating; Then reject even short multibyte strings."""
        for room in ("!" + "a" * 252 + ":hs", "!" + "\u96ea" * 84 + ":hs"):
            with self.subTest(length=len(room)), self.assertRaises(ValueConstraintError):
                require_room_id(room)

    def test_rejects_room_when_domainless_hash_has_bad_length_or_alphabet(self) -> None:
        """Given malformed hashes; When validating; Then reject padding and alternate encodings."""
        room = "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ"
        invalid = (
            "", "!", "!room", room[:-1], room + "A", room + "=", room + "==",
            room[:-1] + "+", room[:-1] + "/", room[:-1] + "\u96ea",
            room[:-1] + "=", room + ":", room + ":bad server",
            room + "/joined_members", room + "?via=server", room + "#fragment",
        )

        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueConstraintError):
                require_room_id(value)

    def test_rejects_room_when_value_is_an_alias_url_or_path(self) -> None:
        """Given alternate target forms; When validating; Then neither resolve nor decode them."""
        invalid = (
            "#alias:example.invalid", "@user:example.invalid", "$event:example.invalid",
            "https://matrix.invalid/!room:example.invalid", "https://matrix.to/#/!room:hs",
            "matrix:roomid/room:example.invalid", "//server/!room:example.invalid",
            "../!room:example.invalid", "%21room%3Aexample.invalid",
            " !room:example.invalid", "!room:example.invalid ",
        )

        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueConstraintError):
                require_room_id(value)

    def test_rejects_room_when_legacy_id_contains_controls_or_path_metacharacters(self) -> None:
        """Given unsafe localparts; When validating; Then fail with a redacted domain error."""
        characters = (
            *(chr(code) for code in range(32)), *(chr(code) for code in range(127, 160)),
            " ", "\u00a0", "\u2003", "\u2028", "\u2029", "/", "\\", "?", "#", "%",
            "\ud800", "\udfff",
        )

        for character in characters:
            room = f"!opaque{character}private:example.invalid"
            with self.subTest(character=repr(character)):
                with self.assertRaises(ValueConstraintError) as raised:
                    require_room_id(room)
                self.assertNotIn("private", str(raised.exception))

    def test_rejects_room_when_legacy_value_attempts_path_injection(self) -> None:
        """Given encoded or literal path traversal; When validating; Then reject before quoting."""
        for localpart in ("../room", "..\\room", "%2f", "%2F", "%5c", "%252f", "%00"):
            with self.subTest(localpart=localpart), self.assertRaises(ValueConstraintError):
                require_room_id(f"!{localpart}:example.invalid")

    def test_rejects_room_when_legacy_server_is_invalid(self) -> None:
        """Given bad domains, IPv6 or ports; When validating; Then retain existing server policy."""
        servers = (
            "", "bad host", "https://example.invalid", "user@example.invalid",
            "example.invalid/path", "example.invalid?query", "example.invalid#fragment",
            "example.invalid\\path", "example%2einvalid", "example.invalid\n",
            "example.invalid:0", "example.invalid:65536", "example.invalid:-1",
            "example.invalid:port", "example.invalid:123456", "example.invalid:443:8448",
            "[::gg]", "[:::]", "[::1", "::1", "[::1]:0", "[::1]:65536",
            "\ud800", "example.invalid\x80",
        )

        for server in servers:
            with self.subTest(server=repr(server)), self.assertRaises(ValueConstraintError):
                require_room_id(f"!opaque:{server}")
