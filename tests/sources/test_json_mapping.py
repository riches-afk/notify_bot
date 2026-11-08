from datetime import UTC, datetime
from unittest import TestCase

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import (
    MAX_JSON_DEPTH,
    JsonContent,
    JsonValue,
    SourceBatch,
    SourceEvent,
)
from relay_engine.domain.polling import SourceError
from relay_engine.domain.source_mapping import JsonEventMapping
from relay_engine.sources.http_mapping import decode_page as decode_http_page
from relay_engine.sources.http_mapping import map_page
from relay_engine.sources.json_mapping import decode_page, map_event


class JsonMappingTests(TestCase):
    def test_preserves_strict_depth_boundary_when_using_shared_or_http_decoder(self) -> None:
        """Given JSON at the historical depth boundary; When decoding; Then retain the document."""
        body = b"[" * MAX_JSON_DEPTH + b"0" + b"]" * MAX_JSON_DEPTH
        expected: JsonValue = 0
        for _ in range(MAX_JSON_DEPTH):
            expected = [expected]
        for decoder in (decode_page, decode_http_page):
            with self.subTest(decoder=decoder):
                self.assertEqual(decoder(body), expected)

    def test_rejects_document_when_shared_or_http_decoder_encounters_unsafe_json(self) -> None:
        """Given nonfinite, non-UTF-8 or too deep JSON; When decoding; Then retain decode errors."""
        bodies = (
            b"{", b'{"payload":NaN}', b'{"payload":Infinity}', b'{"payload":-Infinity}',
            b'{"payload":1e999}', b'{"payload":"\\ud800"}', b'{"\\ud800":0}',
            b'{"payload":"\xff"}', b"[" * (MAX_JSON_DEPTH + 1) + b"0"
            + b"]" * (MAX_JSON_DEPTH + 1),
        )
        for decoder in (decode_page, decode_http_page):
            for body in bodies:
                with (
                    self.subTest(decoder=decoder, body=body),
                    self.assertRaises(SourceError) as raised,
                ):
                    decoder(body)
                self.assertEqual(raised.exception.code, "decode")

    def test_preserves_event_when_shared_mapping_includes_id_and_timestamp(self) -> None:
        """Given nested content and aware time; When mapping; Then preserve HTTP event fields."""
        mapping = JsonEventMapping("data.body", "json", "data.id", "data.at")
        event = map_event({"data": {
            "body": None, "id": " second ", "at": "2026-01-01T02:00:00+02:00",
        }}, mapping)
        self.assertEqual(event, SourceEvent(
            external_id=" second ", occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
            content=JsonContent(value=None),
        ))

    def test_owns_content_when_shared_mapping_receives_mutable_json(self) -> None:
        """Given nested mutable content; When mapping; Then own it independently of input edits."""
        payload: dict[str, JsonValue] = {"items": [1]}
        event = map_event({"payload": payload}, JsonEventMapping("payload", "json"))
        payload["items"] = [2]
        self.assertEqual(event.content, JsonContent(value={"items": [1]}))

    def test_rejects_timestamp_when_shared_mapping_receives_invalid_time(self) -> None:
        """Given invalid or naive timestamps; When mapping; Then preserve mapping errors."""
        mapping = JsonEventMapping("payload", "json", occurred_at_path="at")
        values: tuple[JsonValue, ...] = (
            None, 0, False, [], {}, "invalid", "2026-01-01T00:00:00",
        )
        for value in values:
            with self.subTest(value=value), self.assertRaises(SourceError) as raised:
                map_event({"payload": 0, "at": value}, mapping)
            self.assertEqual(raised.exception.code, "mapping")

    def test_preserves_page_when_http_maps_order_metadata_and_checkpoint(self) -> None:
        """Given ordered records with metadata; When HTTP maps; Then preserve the full batch."""
        settings = HttpExecutionSettings(
            "https://example.invalid/events", "payload", "json", items_path="items",
            external_id_path="id", occurred_at_path="at", cursor_query_param="cursor",
            next_checkpoint_path="next",
        )
        document: JsonValue = {"items": [
            {"id": " second ", "at": "2026-01-01T02:00:00+02:00", "payload": None},
            {"id": "first", "at": "2026-01-01T00:00:00Z", "payload": {"ok": True}},
        ], "next": False}
        batch = map_page(document, settings)
        self.assertEqual(batch, SourceBatch(events=(
            SourceEvent(external_id=" second ", occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                        content=JsonContent(value=None)),
            SourceEvent(external_id="first", occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                        content=JsonContent(value={"ok": True})),
        ), has_checkpoint=True, checkpoint=False))
