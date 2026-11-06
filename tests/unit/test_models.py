import json
from datetime import UTC, datetime
from unittest import TestCase

from pydantic import ValidationError

from relay_engine.domain.models import (
    DeliveryRequest,
    InboundMessage,
    JsonContent,
    SourceBatch,
    SourceEvent,
    TextContent,
)


class ValueModelTests(TestCase):
    def test_retains_schema_when_message_round_trips(self) -> None:
        """Given a public message; When serializing; Then retain the version and content."""
        message = InboundMessage.model_validate(
            {
                "id": "event",
                "source_id": "source",
                "dedup_key": "upstream",
                "occurred_at": None,
                "received_at": datetime(2026, 1, 1, tzinfo=UTC),
                "content": {"kind": "json", "value": {"price": 3}},
                "attributes": {},
                "route_config_hash": "a" * 64,
            }
        )

        encoded = message.model_dump_json()

        self.assertEqual(json.loads(encoded)["schema_version"], 1)
        self.assertEqual(InboundMessage.model_validate_json(encoded), message)

    def test_rejects_value_when_json_is_nonfinite_or_too_deep(self) -> None:
        """Given invalid JSON; When parsing content; Then reject unsafe numeric/depth values."""
        deep = "[" * 65 + "0" + "]" * 65
        for encoded in ("NaN", "Infinity", "-Infinity", deep):
            with self.subTest(encoded=encoded), self.assertRaises(ValidationError):
                JsonContent.model_validate_json('{"value":' + encoded + "}")

    def test_rejects_event_when_timestamp_is_naive(self) -> None:
        """Given a naive upstream timestamp; When parsing an event; Then reject it."""
        raw = {"occurred_at": datetime(2026, 1, 1), "content": {"kind": "text", "text": "x"}}

        with self.assertRaisesRegex(ValidationError, "datetime must include a timezone"):
            SourceEvent.model_validate(raw)

    def test_normalizes_event_timestamp_when_offset_is_not_utc(self) -> None:
        """Given offset datetimes; When creating events; Then store/serialize the instant in UTC."""
        for encoded in ("2026-01-01T08:00:00+08:00", "2025-12-31T19:00:00-05:00"):
            with self.subTest(timestamp=encoded):
                original = datetime.fromisoformat(encoded)

                event = SourceEvent(occurred_at=original, content=TextContent(text="x"))

                timestamp = event.occurred_at
                assert timestamp is not None
                self.assertIs(timestamp.tzinfo, UTC)
                self.assertEqual(timestamp, original)
                self.assertEqual(
                    json.loads(event.model_dump_json())["occurred_at"], "2026-01-01T00:00:00Z"
                )

    def test_normalizes_message_timestamps_when_offsets_are_not_utc(self) -> None:
        """Given offset JSON timestamps; When parsing messages; Then retain the instant in UTC."""
        for encoded in ("2026-01-01T08:00:00+08:00", "2025-12-31T19:00:00-05:00"):
            with self.subTest(timestamp=encoded):
                original = datetime.fromisoformat(encoded)
                raw = json.dumps(
                    {
                        "id": "event",
                        "source_id": "source",
                        "dedup_key": "upstream",
                        "occurred_at": encoded,
                        "received_at": encoded,
                        "content": {"kind": "text", "text": "x"},
                        "attributes": {},
                        "route_config_hash": "a" * 64,
                    }
                )

                message = InboundMessage.model_validate_json(raw)

                for field, timestamp in (
                    ("occurred_at", message.occurred_at),
                    ("received_at", message.received_at),
                ):
                    with self.subTest(field=field):
                        assert timestamp is not None
                        self.assertIs(timestamp.tzinfo, UTC)
                        self.assertEqual(timestamp, original)
                        self.assertEqual(
                            json.loads(message.model_dump_json())[field], "2026-01-01T00:00:00Z"
                        )

    def test_rejects_message_when_timestamp_is_naive(self) -> None:
        """Given either naive message timestamp; When parsing a message; Then reject it."""
        for field in ("occurred_at", "received_at"):
            with self.subTest(field=field):
                raw = {
                    "id": "event",
                    "source_id": "source",
                    "dedup_key": "upstream",
                    "occurred_at": datetime(2026, 1, 1, tzinfo=UTC),
                    "received_at": datetime(2026, 1, 1, tzinfo=UTC),
                    "content": {"kind": "text", "text": "x"},
                    "attributes": {},
                    "route_config_hash": "a" * 64,
                }
                raw[field] = datetime(2026, 1, 1)

                with self.assertRaisesRegex(ValidationError, "datetime must include a timezone"):
                    InboundMessage.model_validate(raw)

    def test_rejects_batch_when_limits_are_exceeded(self) -> None:
        """Given oversized events/batches; When parsing; Then no checkpoint can be accepted."""
        for raw in (
            {"events": [{"content": {"kind": "text", "text": "x" * 262144}}]},
            {"events": [{"content": {"kind": "text", "text": "x"}}] * 101},
        ):
            with self.subTest(kind=len(raw["events"])), self.assertRaises(ValidationError):
                SourceBatch.model_validate({**raw, "has_checkpoint": True, "checkpoint": "next"})

    def test_preserves_null_checkpoint_when_flag_is_present(self) -> None:
        """Given null checkpoints; When parsing batches; Then preserve update versus absence."""
        absent = SourceBatch(events=())

        explicit = SourceBatch(events=(), has_checkpoint=True, checkpoint=None)

        self.assertFalse(absent.has_checkpoint)
        self.assertTrue(explicit.has_checkpoint)
        self.assertIsNone(explicit.checkpoint)

    def test_rejects_checkpoint_when_batch_does_not_declare_an_update(self) -> None:
        """Given a checkpoint value; When update is false; Then reject ambiguous state."""
        with self.assertRaises(ValidationError):
            SourceBatch(events=(), checkpoint="next")

    def test_copies_json_when_models_cross_a_boundary(self) -> None:
        """Given mutable JSON; When copying into events; Then no caller shares its storage."""
        original: dict[str, list[int]] = {"numbers": [1]}
        content = JsonContent.model_validate({"value": original})
        event = SourceEvent(content=content)

        original["numbers"].append(2)
        if isinstance(content.value, dict):
            content.value["new"] = 3

        self.assertEqual(event.content.model_dump(), {"kind": "json", "value": {"numbers": [1]}})

    def test_rejects_request_when_claim_or_unsupported_content_is_included(self) -> None:
        """Given a send request; When including persistence or media fields; Then reject them."""
        raw = {
            "delivery_id": "d",
            "event_id": "e",
            "route_id": "r",
            "target_id": "t",
            "destination": {"url_env": "DESTINATION"},
            "content": {"kind": "text", "text": "hello"},
        }

        for extra in ({"claim_token": "claim"}, {"content": {"kind": "image", "url": "x"}}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                DeliveryRequest.model_validate({**raw, **extra})

    def test_rejects_mutation_when_model_is_frozen(self) -> None:
        """Given text content; When assigning a field; Then preserve the value contract."""
        content = TextContent(text="original")

        with self.assertRaises(ValidationError):
            content.text = "changed"
