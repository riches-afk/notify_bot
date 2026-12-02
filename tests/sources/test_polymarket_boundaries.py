import gzip
import hashlib
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_wire import PolymarketCorePage, PolymarketHeader
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import digest_text


class PolymarketBoundaryTests(IsolatedAsyncioTestCase):
    async def test_rejects_page_when_core_or_whole_json_is_malformed(self) -> None:
        """Given malformed core or whole JSON; When fetched; Then fail safely without state."""
        invalid: list[JsonValue] = [
            {}, None, [1], [{}], [{"id": ""}], [{"id": "  "}], [{"id": 1}], [{"id": True}],
            [{"id": "1", "title": " "}], [{"id": "1", "title": 12}],
            [event("1"), event("1")], [event(str(index)) for index in range(11)],
        ]
        bodies = [json.dumps(value).encode() for value in invalid]
        bodies.extend((b"not-json-private", b"\xff", b'[{"id":"\\ud800"}]',
                       b'[{"id":"1","volume24hr":NaN}]',
                       b'[{"id":"1","volume24hr":1e999}]',
                       b'[{"id":"1","ignored":Infinity}]'))
        with https_server() as server:
            async with polymarket_source(server) as source:
                for body in bodies:
                    server.enqueue(HttpResponse(body=body))
                    with self.subTest(body=body), self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertNotIn("private", str(raised.exception))
                    self.assertTrue(raised.exception.__context__ is None
                                    or raised.exception.__suppress_context__)
                server.enqueue(response([event("1")]))
                recovered = await source.fetch(None)
        self.assertEqual(recovered.checkpoint, {
            "version": 1, "last_signature": hashlib.sha256(b'["1"]').hexdigest(),
            "revision": 1,
        })

    async def test_keeps_title_only_when_optional_slug_or_volume_is_malformed(self) -> None:
        """Given bad metadata and valid core; When fetched; Then retain core and report ERROR."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"slug": "../private"}, {"slug": ""}, {"slug": []},
            {"volume24hr": "12"}, {"volume24hr": True}, {"volume24hr": -1},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for fields in invalid:
                    with self.subTest(fields=fields):
                        with self.assertRaises(ValidationError):
                            PolymarketHeader.model_validate(fields)
                        server.enqueue(response([{**event("1", "Safe core"), **fields}]))
                        with self.assertLogs(level="ERROR") as captured:
                            batch = await source.fetch(None)
                        self.assertTrue(batch.has_checkpoint)
                        self.assertEqual(digest_text(batch),
                                         "Polymarket · TOP 10\n\n01 · Safe core")
                        self.assertNotIn("private", "\n".join(captured.output))

    async def test_rejects_checkpoint_when_shape_or_version_is_invalid(self) -> None:
        """Given corrupt or future durable state; When fetched; Then reject before any I/O."""
        valid: dict[str, JsonValue] = {"version": 1, "last_signature": "a" * 64, "revision": 1}
        invalid: list[JsonValue] = [0, "private", [], {}, {**valid, "version": 2},
            {**valid, "version": True}, {**valid, "version": "1"},
            {**valid, "revision": 0}, {**valid, "revision": True},
            {**valid, "revision": 1.5}, {**valid, "last_signature": "A" * 64},
            {**valid, "last_signature": "abc"}, {**valid, "extra": "private"}]
        with https_server() as server:
            async with polymarket_source(server) as source:
                for checkpoint in invalid:
                    with (self.subTest(checkpoint=checkpoint),
                          self.assertRaises(SourceError) as raised):
                        await source.fetch(checkpoint)
                    self.assertEqual(raised.exception.code, "checkpoint")
            self.assertTrue(server.records.empty())

    async def test_bounds_decoded_body_when_server_compresses_or_overstates_length(self) -> None:
        """Given decoded limits; When streaming; Then apply byte limits, not trusted headers."""
        cases = (
            (b"[]", (), 2, True), (b"[] ", (), 2, False),
            (gzip.compress(b"[]"), (("Content-Encoding", "gzip"),), 2, True),
            (gzip.compress(b"[]" + b" " * 20000), (("Content-Encoding", "gzip"),), 8192, False),
            (b"[]" + b" " * 20000, (("Content-Length", "9999999"),), 8192, False),
        )
        with https_server() as server:
            for body, headers, limit, accepted in cases:
                server.enqueue(HttpResponse(body=body, headers=headers))
                async with polymarket_source(server, PolymarketSettings(
                    max_decoded_response_bytes=limit,
                )) as source:
                    with self.subTest(limit=limit, headers=headers):
                        if accepted:
                            self.assertTrue((await source.fetch(None)).has_checkpoint)
                        else:
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                            self.assertEqual(raised.exception.code, "limit")

    async def test_rejects_digest_when_complete_event_exceeds_effective_cap(self) -> None:
        """Given a reduced engine event cap; When rendering; Then reject rather than truncate."""
        with https_server() as server:
            server.enqueue(response([event("1", "x" * 500)]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=250)) as source:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
        self.assertEqual(raised.exception.code, "limit")

    async def test_rejects_tls_when_loopback_certificate_is_untrusted(self) -> None:
        """Given an unknown CA and poisoned environment; When fetched; Then keep TLS verified."""
        with https_server() as server, patch.dict("os.environ", {
            "HTTPS_PROXY": "http://127.0.0.1:1", "SSL_CERT_FILE": str(server.certificate_path),
        }):
            source = PolymarketTop10Source(PolymarketSettings(), endpoint=server.url + "/events")
            try:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
                self.assertEqual(raised.exception.code, "request")
                self.assertTrue(server.records.empty())
            finally:
                await source.aclose()

    async def test_sends_once_when_response_is_error_or_redirect(self) -> None:
        """Given failure or redirect; When fetched; Then perform no retry or redirected GET."""
        with https_server() as server, https_server() as destination:
            async with polymarket_source(server) as source:
                for status in (301, 302, 307, 429, 500, 503):
                    server.enqueue(HttpResponse(status=status, headers=((
                        "Location", destination.url + "/private",
                    ),)))
                    with self.subTest(status=status), self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertEqual(raised.exception.code, "response")
                self.assertEqual(server.records.qsize(), 6)
                self.assertTrue(destination.records.empty())

    def test_rejects_settings_when_limits_are_invalid(self) -> None:
        """Given unsupported limits; When constructed; Then reject before allocating an SDK."""
        for limit in (0, -1, 262145, True):
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                PolymarketSettings(max_event_bytes=limit)
        for limit in (0, -1, 33554433, True):
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                PolymarketSettings(max_decoded_response_bytes=limit)
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueConstraintError):
                PolymarketSettings(timeout_seconds=timeout)
        for top_n in (9, 101, True, False, 20.0, "20", None):
            with self.subTest(top_n=top_n):
                self.assertRaises(ValueConstraintError, PolymarketSettings, top_n=top_n)

    def test_bounds_core_page_when_count_reaches_global_maximum(self) -> None:
        # Given the untrusted core page with the global maximum or one more parent.
        for count in (100, 101):
            parents = [event(str(index)) for index in range(count)]
            with self.subTest(count=count):
                # When parsing independently of the configured source limit.
                if count == 100:
                    page = PolymarketCorePage.model_validate(parents)
                    # Then the full global maximum is retained in order.
                    self.assertEqual([parent.id for parent in page.root],
                                     [str(index) for index in range(count)])
                else:
                    with self.assertRaises(ValidationError) as raised:
                        PolymarketCorePage.model_validate(parents)
                    # Then the wire format itself rejects larger responses.
                    self.assertEqual(raised.exception.errors()[0]["type"], "too_long")
