from dataclasses import FrozenInstanceError, replace
from inspect import signature
from unittest import TestCase

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix import MatrixConnection, MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions


def connection() -> MatrixConnection:
    return MatrixConnection(
        homeserver="https://matrix.example.invalid", user_id="@relay:example.invalid",
        device_id="RELAY_DEVICE", access_token="synthetic-private-token",
        pickle_key="synthetic-pickle-key-0123456789-ABCDEF",
    )


class MatrixOptionsTests(TestCase):
    def test_preserves_defaults_when_options_round_trip(self) -> None:
        """Given empty options; When normalized and replayed; Then keep the secret-free wire."""
        options = MatrixOptions()

        replayed = MatrixOptions.model_validate_json(options.model_dump_json())

        self.assertEqual(replayed.model_dump(), {
            "homeserver_env": "MATRIX_HOMESERVER", "user_id_env": "MATRIX_USER_ID",
            "device_id_env": "MATRIX_DEVICE_ID", "access_token_env": "MATRIX_ACCESS_TOKEN",
            "pickle_key_env": "MATRIX_PICKLE_KEY", "crypto_store_path": "./data/matrix",
            "timeout_seconds": 30, "max_concurrency": 1,
        })

    def test_rejects_names_when_environment_reference_is_not_a_name(self) -> None:
        """Given malformed env names; When parsing options; Then reject every secret field."""
        for field in (
            "homeserver_env", "user_id_env", "device_id_env", "access_token_env", "pickle_key_env",
        ):
            for value in ("", "9BAD", "BAD NAME", "${ENV:TOKEN}", "https://private.invalid"):
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    MatrixOptions.model_validate({field: value})

    def test_rejects_options_when_policy_or_store_is_invalid(self) -> None:
        """Given invalid settings; When parsing; Then refuse coercions and remote paths."""
        invalid = (
            {"timeout_seconds": 0}, {"timeout_seconds": -1}, {"timeout_seconds": True},
            {"timeout_seconds": 1.5}, {"timeout_seconds": "30"}, {"max_concurrency": 2},
            {"max_concurrency": True}, {"crypto_store_path": ""}, {"crypto_store_path": "  "},
            {"crypto_store_path": "s3://bucket/store"}, {"crypto_store_path": "file:///store"},
            {"crypto_store_path": "//server/store"}, {"crypto_store_path": "\\\\server\\store"},
            {"crypto_store_path": "store\x00path"}, {"internal_retries": 1},
        )
        for document in invalid:
            with self.subTest(document=document), self.assertRaises(ValidationError):
                MatrixOptions.model_validate(document)

    def test_rejects_mutation_when_options_are_constructed(self) -> None:
        """Given typed options; When changing policy; Then keep the handle settings immutable."""
        options = MatrixOptions()

        with self.assertRaises(ValidationError):
            options.timeout_seconds = 60


class MatrixValueTests(TestCase):
    def test_hides_metadata_when_connection_is_rendered(self) -> None:
        """Given private metadata; When rendering the connection; Then reveal no resolved values."""
        value = connection()

        rendered = repr(value)

        for secret in (
            value.homeserver, value.user_id, value.device_id, value.access_token, value.pickle_key,
        ):
            self.assertNotIn(secret, rendered)
        for name in ("device_id", "access_token", "pickle_key"):
            with self.assertRaises(FrozenInstanceError):
                setattr(value, name, "CHANGED")

    def test_rejects_connection_when_origin_is_not_https_only(self) -> None:
        """Given unsafe origins; When constructing; Then reject without echoing the URL."""
        origins = (
            "http://matrix.invalid", "https://user:private@matrix.invalid",
            "https://matrix.invalid/path", "https://matrix.invalid?secret",
            "https://matrix.invalid#secret", "https://matrix.invalid?", "https://matrix.invalid#",
            "https://", "https://matrix.invalid:bad", "https://matrix.invalid:70000",
            "https://matrix.invalid\n", "https://matrix.invalid\\private",
        )
        for origin in origins:
            with self.subTest(origin=origin), self.assertRaises(ValueConstraintError) as raised:
                replace(connection(), homeserver=origin)
            self.assertNotIn(origin, str(raised.exception))

    def test_accepts_origin_when_it_has_root_path_or_explicit_port(self) -> None:
        """Given valid HTTPS origins; When constructing; Then preserve configured identity."""
        for origin in ("https://matrix.invalid/", "https://matrix.invalid:8448", "https://[::1]:8448"):
            with self.subTest(origin=origin):
                self.assertEqual(replace(connection(), homeserver=origin).homeserver, origin)

    def test_rejects_connection_when_identity_or_key_is_invalid(self) -> None:
        """Given malformed local values; When constructing; Then fail with safe typed errors."""
        invalid = (
            {"user_id": "relay:example.invalid"}, {"user_id": "@relay"},
            {"user_id": "@relay:https://example.invalid"}, {"user_id": "@relay:bad host"},
            {"device_id": ""}, {"device_id": "  "}, {"access_token": ""},
            {"access_token": "  "}, {"pickle_key": "DEFAULT_KEY"},
            {"pickle_key": "x" * 31}, {"pickle_key": " " * 32},
        )
        for changes in invalid:
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValueConstraintError):
                replace(connection(), **changes)

    def test_rejects_message_when_room_is_not_canonical(self) -> None:
        """Given aliases, URLs or bad IDs; When constructing; Then reject alternate targets."""
        for room in (
            "", "#alias:example.invalid", "https://matrix.invalid/!room:example.invalid",
            "!room", "!room:", "!room:bad host", " !room:example.invalid",
            "!room:example.invalid/path", "!room:example.invalid?query",
        ):
            with self.subTest(room=room), self.assertRaises(ValueConstraintError):
                MatrixMessage(room, "body", "relay-transaction")

    def test_preserves_message_when_text_contains_unicode_and_whitespace(self) -> None:
        """Given canonical room and text; When constructing; Then preserve the exact payload."""
        body = "  synthetic \u96ea\n\t "

        message = MatrixMessage("!room:example.invalid", body, "relay-transaction")

        self.assertEqual(message.body, body)
        self.assertIsNone(message.formatted_body)
        self.assertNotIn(body, repr(message))
        for name in ("room_id", "body", "transaction_id", "formatted_body"):
            with self.assertRaises(FrozenInstanceError):
                setattr(message, name, "changed")

    def test_hides_formatted_body_when_optional_keyword_is_supplied(self) -> None:
        """Given rich content; When using its keyword; Then retain privacy and positional API."""
        formatted = "<strong>private rich content</strong>"

        message = MatrixMessage("!room:example.invalid", "body", "tx", formatted_body=formatted)

        self.assertEqual(message.formatted_body, formatted)
        self.assertNotIn(formatted, repr(message))
        with self.assertRaises(TypeError):
            signature(MatrixMessage).bind("!room:example.invalid", "body", "tx", formatted)

    def test_rejects_envelopes_when_required_values_are_empty(self) -> None:
        """Given empty envelope fields; When constructing; Then reject invalid port values."""
        for body, transaction in (("", "relay-tx"), ("body", "")):
            with self.subTest(body=body), self.assertRaises(ValueConstraintError):
                MatrixMessage("!room:example.invalid", body, transaction)
        with self.assertRaises(ValueConstraintError):
            MatrixReceipt("")


class MatrixSessionErrorTests(TestCase):
    def test_rejects_retry_after_when_delay_is_invalid(self) -> None:
        """Given unsupported retry delays; When constructing; Then keep errors safe and typed."""
        for delay in (-1.0, float("inf"), float("nan")):
            with self.subTest(delay=delay), self.assertRaises(ValueConstraintError):
                MatrixSessionError("rate_limited", delay)

    def test_retains_error_when_traceback_is_attached(self) -> None:
        """Given a typed failure; When raised; Then remain mutable for traceback ownership."""
        error = MatrixSessionError("rate_limited", 7.5)

        with self.assertRaises(MatrixSessionError) as raised:
            raise error

        self.assertIs(raised.exception, error)
        self.assertEqual((error.category, error.retry_after_seconds), ("rate_limited", 7.5))
