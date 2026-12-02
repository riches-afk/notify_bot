import json
from unittest import TestCase

from pydantic import ValidationError

from relay_engine.domain import models
from relay_engine.domain.models import (
    DeliveryIntent,
    DeliveryRequest,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from tests.unit.processing_fixture import inbound


class TextPresentationTests(TestCase):
    def test_preserves_legacy_shape_when_presentation_is_absent_or_null(self) -> None:
        """Given old text; When dumping directly or nested; Then retain the exact wire shape."""
        for raw in ({"text": "hello"}, {"text": "hello", "presentation": None}):
            with self.subTest(raw=raw):
                content = TextContent.model_validate(raw)
                event = SourceEvent(content=content)
                intent = DeliveryIntent(route_id="r", target_id="t", client_id="c",
                                        destination={}, content=content)
                request = DeliveryRequest(delivery_id="d", event_id="e", route_id="r",
                                          target_id="t", destination={}, content=content)

                self.assertEqual(content.model_dump(), {"kind": "text", "text": "hello"})
                self.assertEqual(content.model_dump_json(), '{"kind":"text","text":"hello"}')
                for parent in (event, inbound(content), intent, request):
                    self.assertEqual(parent.model_dump()["content"],
                                     {"kind": "text", "text": "hello"})
                    self.assertEqual(json.loads(parent.model_dump_json())["content"],
                                     {"kind": "text", "text": "hello"})
                self.assertEqual(event.model_dump_json(),
                    '{"external_id":null,"occurred_at":null,"content":'
                    '{"kind":"text","text":"hello"},"attributes":{}}')
                self.assertEqual(json.loads(SourceBatch(events=(event,)).model_dump_json()), {
                    "events": [{"external_id": None, "occurred_at": None,
                                "content": {"kind": "text", "text": "hello"}, "attributes": {}}],
                    "has_checkpoint": False, "checkpoint": None,
                })

    def test_round_trips_spans_when_plain_text_matches_link_rendering(self) -> None:
        """Given bold, linked and plain spans; When round-tripping; Then preserve typed content."""
        raw = {"kind": "text", "text": "Market\nRead (https://example.com/a?x=1&y=2)",
               "presentation": {"version": 1, "spans": [
                   {"text": "Market", "bold": True, "url": None},
                   {"text": "\n", "bold": False, "url": None},
                   {"text": "Read", "bold": False, "url": "https://example.com/a?x=1&y=2"},
               ]}}

        content = TextContent.model_validate_json(json.dumps(raw))

        self.assertEqual(content.model_dump(mode="json"), raw)
        self.assertEqual(TextContent.model_validate(content.model_dump()), content)
        self.assertEqual(TextContent.model_validate_json(content.model_dump_json()), content)
        self.assertEqual(SourceEvent.model_validate_json(
            SourceEvent(content=content).model_dump_json()).content, content)

    def test_constructs_immutable_values_when_presentation_uses_defaults(self) -> None:
        """Given typed values; When attaching presentation; Then freeze spans and version one."""
        span = models.TextSpan(text="hello")
        presentation = models.TextPresentation(spans=(span,))

        content = TextContent(text="hello", presentation=presentation)

        self.assertEqual((span.bold, span.url, presentation.version), (False, None, 1))
        self.assertEqual(content.presentation, presentation)
        with self.assertRaises(ValidationError):
            span.text = "changed"
        with self.assertRaises(ValidationError):
            presentation.spans = ()
        with self.assertRaises(ValidationError):
            content.presentation = None

    def test_rejects_presentation_when_rendered_text_differs(self) -> None:
        """Given inconsistent linked or plain text; When parsing; Then reject stale spans."""
        for text in ("Read", "Read https://example.com", "Read (https://example.com) "):
            raw = {"text": text, "presentation": {"spans": [
                {"text": "Read", "url": "https://example.com"},
            ]}}

            with self.subTest(text=text), self.assertRaisesRegex(
                ValidationError, "presentation must render to text"
            ):
                TextContent.model_validate_json(json.dumps(raw))

    def test_rejects_link_when_scheme_authority_port_or_characters_are_unsafe(self) -> None:
        """Given unsafe URLs; When parsing linked spans; Then reject rather than normalize."""
        links = ("http://example.com", "javascript:alert(1)", "//example.com", "https:///path",
                  "https://user@example.com", "https://user:password@example.com",
                  "https://@example.com", "https://example.com:bad", "https://example.com:65536",
                  "https://example.com:", "https://example.com:0",
                  "https:example.com", "https:/example.com",
                 "https://[::1", "https://example.com:\\443", " https://example.com",
                 "https://example.com/a b", "https://example.com/\tpath",
                 "https://example.com/\npath", "https://example.com/\rpath",
                 "https://example.com/\x00path", "https://example.com/\x1fpath",
                 "https://example.com/\x7fpath", "https://example.com/\x85path",
                 "https://example.com/\u00a0path")
        for url in links:
            raw = {"text": f"Read ({url})", "presentation": {"spans": [
                {"text": "Read", "url": url},
            ]}}

            with self.subTest(url=url), self.assertRaises(ValidationError):
                TextContent.model_validate_json(json.dumps(raw))

    def test_accepts_link_when_https_has_host_and_valid_optional_port(self) -> None:
        """Given valid HTTPS URLs; When parsing; Then retain the original link bytes."""
        for url in ("https://example.com", "https://example.com:443/path#part",
                    "https://[::1]:8443/a", "https://example.com/a%20b?q=%26",
                    "HTTPS://EXAMPLE.COM/path"):
            raw = {"text": f"Read ({url})", "presentation": {"version": 1, "spans": [
                {"text": "Read", "bold": True, "url": url},
            ]}}

            content = TextContent.model_validate_json(json.dumps(raw))

            self.assertEqual(content.model_dump(mode="json"), {"kind": "text", **raw})

    def test_rejects_presentation_when_version_fields_or_types_are_unknown(self) -> None:
        """Given unsupported shapes; When parsing presentation; Then fail closed."""
        invalid = ({"version": 2, "spans": [{"text": "x"}]},
                   {"spans": [{"text": "x"}], "html": "<b>x</b>"},
                   {"spans": [{"text": "x", "italic": True}]},
                   {"spans": [{"text": "x", "bold": "true"}]},
                   {"spans": [{"text": 1}]}, {"spans": [{"text": "x", "url": 1}]})
        for presentation in invalid:
            with self.subTest(presentation=presentation), self.assertRaises(ValidationError):
                TextContent.model_validate_json(json.dumps({"text": "x",
                                                           "presentation": presentation}))

    def test_accepts_empty_spans_when_text_is_empty(self) -> None:
        """Given an empty presentation; When parsing empty text; Then preserve the valid value."""
        content = TextContent.model_validate_json('{"text":"","presentation":{"spans":[]}}')

        self.assertEqual(content.model_dump(mode="json"), {
            "kind": "text", "text": "", "presentation": {"version": 1, "spans": []},
        })
