import json
from unittest import TestCase

from relay_engine.domain.models import (
    MAX_JSON_DEPTH,
    JsonContent,
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.polling import SourceError
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_mapping import map_message


class WebSocketMappingTests(TestCase):
    def test_maps_one_event_when_text_message_has_nested_fields(self) -> None:
        """Given nested text and metadata; When mapping; Then emit one checkpoint-free event."""
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "data.body", "text", external_id_path="data.id",
        )
        message = (
            '{"data":{"body":"  hello\\n","id":" second "},'
            '"occurred_at":"2026-01-01T00:00:00Z","next":"ignored"}'
        )
        batch = map_message(message, settings)
        self.assertEqual(batch, SourceBatch(events=(SourceEvent(
            external_id=" second ", content=TextContent(text="  hello\n"),
        ),), has_checkpoint=False, checkpoint=None))

    def test_maps_json_when_binary_message_contains_valid_utf8(self) -> None:
        """Given every JSON content shape; When mapping UTF-8 binary; Then preserve its value."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "payload", "json")
        values: tuple[JsonValue, ...] = (None, False, 0, 2.5, "\u00e9", [1, None], {"ok": True})
        for value in values:
            message = json.dumps({"payload": value}, ensure_ascii=False).encode("utf-8")
            with self.subTest(value=value):
                batch = map_message(message, settings)
                self.assertEqual(batch.events, (SourceEvent(content=JsonContent(value=value)),))
                self.assertFalse(batch.has_checkpoint)
                self.assertIsNone(batch.checkpoint)

    def test_rejects_message_when_json_or_utf8_is_invalid(self) -> None:
        """Given unsafe JSON or binary; When mapping; Then expose only the decode error code."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "payload", "json")
        messages: tuple[str | bytes, ...] = (
            "{", "", '{"payload":NaN}', '{"payload":Infinity}', '{"payload":-Infinity}',
            '{"payload":1e999}', '{"payload":"\\ud800"}', '{"\\ud800":1,"payload":0}',
            '{"payload":"\ud800"}', b'{"payload":"\xff"}', b"\x00\xff\x80",
            '{"payload":0}'.encode("utf-16"), "[" * 1000 + "0" + "]" * 1000,
            '{"payload":0,"ignored":' + "[" * MAX_JSON_DEPTH + "0" + "]" * MAX_JSON_DEPTH + "}",
        )
        for message in messages:
            with self.subTest(message=repr(message[:30])), self.assertRaises(SourceError) as raised:
                map_message(message, settings)
            self.assertEqual(raised.exception.code, "decode")
            self.assertEqual(str(raised.exception), "decode")

    def test_rejects_message_when_content_path_is_missing_or_not_an_object(self) -> None:
        """Given missing keys or arrays along a path; When mapping; Then reject without coercion."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "data.body", "json")
        for message in ("null", "0", "[]", "{}", '{"data":null}', '{"data":[{"body":0}]}'):
            with self.subTest(message=message), self.assertRaises(SourceError) as raised:
                map_message(message, settings)
            self.assertEqual(raised.exception.code, "mapping")

    def test_rejects_message_when_path_attempts_array_indexing(self) -> None:
        """Given an array and a numeric path; When mapping; Then use object keys only."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "data.0.body", "json")
        with self.assertRaises(SourceError) as raised:
            map_message('{"data":[{"body":0}]}', settings)
        self.assertEqual(raised.exception.code, "mapping")

    def test_rejects_text_when_content_is_not_a_string(self) -> None:
        """Given non-string JSON content; When mapping text; Then never stringify the value."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "payload", "text")
        values: tuple[JsonValue, ...] = (None, False, 0, 2.5, [], {})
        for value in values:
            with self.subTest(value=value), self.assertRaises(SourceError) as raised:
                map_message(json.dumps({"payload": value}), settings)
            self.assertEqual(raised.exception.code, "mapping")

    def test_rejects_identifier_when_configured_id_is_missing_or_not_nonblank_text(self) -> None:
        """Given missing or unusable IDs; When mapping; Then require a nonblank string."""
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "payload", "json", external_id_path="id",
        )
        values: tuple[JsonValue, ...] = (None, False, 0, 2.5, [], {}, "", "  ")
        messages = ('{"payload":0}',) + tuple(
            json.dumps({"payload": 0, "id": value})
            for value in values
        )
        for message in messages:
            with self.subTest(message=message), self.assertRaises(SourceError) as raised:
                map_message(message, settings)
            self.assertEqual(raised.exception.code, "mapping")

    def test_accepts_message_when_utf8_size_equals_message_limit(self) -> None:
        """Given multibyte JSON at the exact cap; When mapping either frame type; Then accept."""
        message = '{"payload":"\u00e9"}'
        body = message.encode("utf-8")
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "payload", "text", max_message_bytes=len(body),
        )
        for frame in (message, body):
            with self.subTest(frame=frame):
                batch = map_message(frame, settings)
                self.assertEqual(batch.events, (SourceEvent(content=TextContent(text="\u00e9")),))

    def test_rejects_message_when_utf8_size_exceeds_message_limit(self) -> None:
        """Given a cap one byte below UTF-8 size; When mapping either frame type; Then reject."""
        message = '{"payload":"\u00e9"}'
        body = message.encode("utf-8")
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "payload", "text", max_message_bytes=len(body) - 1,
        )
        for frame in (message, body):
            with self.subTest(frame=frame), self.assertRaises(SourceError) as raised:
                map_message(frame, settings)
            self.assertEqual(raised.exception.code, "limit")

    def test_accepts_event_when_serialized_size_equals_lower_event_limit(self) -> None:
        """Given an event at its smaller configured cap; When mapping; Then accept exactly it."""
        event = SourceEvent(content=TextContent(text="hello"))
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "payload", "text",
            max_event_bytes=len(event.model_dump_json().encode("utf-8")),
        )
        batch = map_message('{"payload":"hello"}', settings)
        self.assertEqual(batch.events, (event,))

    def test_rejects_event_when_serialized_size_exceeds_lower_event_limit(self) -> None:
        """Given a cap below the serialized event size; When mapping; Then enforce the lower cap."""
        event = SourceEvent(content=TextContent(text="hello"))
        settings = WebSocketExecutionSettings(
            "wss://example.invalid/events", "payload", "text",
            max_event_bytes=len(event.model_dump_json().encode("utf-8")) - 1,
        )
        with self.assertRaises(SourceError) as raised:
            map_message('{"payload":"hello"}', settings)
        self.assertEqual(raised.exception.code, "limit")

    def test_rejects_event_when_global_event_cap_is_exceeded(self) -> None:
        """Given content within message but outside event cap; When mapping; Then reject safely."""
        settings = WebSocketExecutionSettings("wss://example.invalid/events", "payload", "text")
        with self.assertRaises(SourceError) as raised:
            map_message('{"payload":"' + "x" * 262_144 + '"}', settings)
        self.assertEqual(raised.exception.code, "limit")
