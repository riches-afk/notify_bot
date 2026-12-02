import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_tags import PolymarketTagCollection, has_excluded_tag
from relay_engine.domain.polymarket_wire import PolymarketHeader
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import digest_text
from tests.sources.test_polymarket_parse_logging import fallback_parent


class PolymarketTagValidationTests(IsolatedAsyncioTestCase):
    async def test_rejects_whole_page_when_excluded_tag_is_first_or_late(self) -> None:
        """Given eligible siblings and a valid match; When fetched; Then return no partial batch."""
        collections: tuple[JsonValue, ...] = (
            [{"id": "21"}], [{"id": "9"}, {"id": "10"}, {"id": "21"}],
        )
        with https_server() as server:
            async with polymarket_source(server, exclude_tag_ids=frozenset({"21"})) as source:
                for tags in collections:
                    with self.subTest(tags=tags):
                        server.enqueue(response([
                            event("eligible"), {**event("excluded"), "tags": tags},
                            event("sibling"),
                        ]))
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                        self.assertEqual(str(raised.exception), "mapping")
                        self.assertIsNone(raised.exception.__cause__)
                        self.assertTrue(raised.exception.__suppress_context__)
                        self.assertEqual(server.records.qsize(), 1)
                        server.records.get_nowait()

    async def test_maps_safely_when_enabled_tags_are_malformed(self) -> None:
        """Given private malformed tag collections; When fetched; Then map without diagnostics."""
        malformed: tuple[JsonValue, ...] = (
            "private-tags", {"private": "value"}, [None], [1], [[]], [{}],
            [{"id": None}], [{"id": True}], [{"id": 21}], [{"id": "private-id"}],
            [{"id": "21"}, {"id": "01"}],
        )
        with https_server() as server:
            async with polymarket_source(server, exclude_tag_ids=frozenset({"21"})) as source:
                for tags in malformed:
                    with self.subTest(tags=tags):
                        server.enqueue(response([{**event("private-parent"), "tags": tags}]))
                        with (self.assertNoLogs("relay_engine.sources.polymarket_top10"),
                              self.assertRaises(SourceError) as raised):
                            await source.fetch(None)
                        self.assertEqual(str(raised.exception), "mapping")
                        self.assertIsNone(raised.exception.__cause__)
                        self.assertTrue(raised.exception.__suppress_context__)
                        self.assertEqual(server.records.qsize(), 1)
                        server.records.get_nowait()

    async def test_retains_events_when_tags_are_absent_empty_or_only_labels_match(self) -> None:
        """Given unclassified or nonmatching IDs; When enabled; Then labels never exclude events."""
        parents: list[dict[str, JsonValue]] = [event("missing"), {**event("null"), "tags": None},
                   {**event("empty"), "tags": []}, {**event("label"), "tags": [
                       {"id": "9", "label": "21", "slug": "21"},
                       {"id": "10", "label": [], "slug": {}},
                   ]}]
        with https_server() as server:
            server.enqueue(response(parents))
            async with polymarket_source(server, exclude_tag_ids=frozenset({"21"})) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
            f"{rank:02d} · Parent event (https://polymarket.com/event/event-{identifier})\n"
            "Vol：12.5 · Mkts：0/0"
            for rank, identifier in enumerate(("missing", "null", "empty", "label"), 1)
        ])

    async def test_skips_fallback_reports_when_tags_reject_bad_optional_siblings(self) -> None:
        """Given bad optional siblings and tags; When rejected; Then never report fallback."""
        collections: tuple[JsonValue, ...] = ([{"id": "21"}], [{"id": "private-tag"}])
        with https_server() as server:
            for callback_enabled in (False, True):
                for tags in collections:
                    ordinals: list[int] = []
                    server.enqueue(response([
                        fallback_parent("optional-first"), {**event("rejected"), "tags": tags},
                        fallback_parent("optional-last"),
                    ]))
                    async with polymarket_source(
                        server, exclude_tag_ids=frozenset({"21"}),
                        on_parse_fallback=ordinals.append if callback_enabled else None,
                    ) as source:
                        with (self.assertNoLogs("relay_engine.sources.polymarket_top10"),
                              self.assertRaises(SourceError) as raised):
                            await source.fetch(None)
                    self.assertEqual(raised.exception.code, "mapping")
                    self.assertEqual(ordinals, [])

    async def test_preserves_reporter_and_cleanup_when_eligible_details_fail(self) -> None:
        """Given eligible parents with bad details; When enabled; Then close before reports."""
        order: list[str] = []
        parents = [event("healthy"), fallback_parent("second"), fallback_parent("third")]

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                yield json.dumps(parents).encode()

            async def aclose(self) -> None:
                order.append("closed")

        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=Body())

        source = PolymarketTop10Source(
            PolymarketSettings(), exclude_tag_ids=frozenset({"21"}),
            on_parse_fallback=lambda ordinal: order.append(str(ordinal)),
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        self.addAsyncCleanup(source.aclose)

        with self.assertNoLogs("relay_engine.sources.polymarket_top10"):
            batch = await source.fetch(None)

        self.assertEqual(order, ["closed", "2", "3"])
        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
            "01 · Parent event (https://polymarket.com/event/event-healthy)\nVol：12.5 · Mkts：0/0",
            "02 · private-title-canary (https://polymarket.com/event/event-second)\n"
            "Vol：12.5 · Mkts：0/1",
            "03 · private-title-canary (https://polymarket.com/event/event-third)\n"
            "Vol：12.5 · Mkts：0/1",
        ])

    async def test_propagates_callback_defects_when_enabled_page_is_eligible(self) -> None:
        """Given a broken reporter; When eligible fallback runs; Then preserve the defect."""
        with https_server() as server:
            for failure in (TimeoutError("private-timeout"), LookupError("private-defect"),
                            asyncio.CancelledError(), SourceError("decode")):
                def fail(ordinal: int, failure: BaseException = failure) -> None:
                    raise failure

                server.enqueue(response([fallback_parent()]))
                async with polymarket_source(
                    server, exclude_tag_ids=frozenset({"21"}), on_parse_fallback=fail,
                ) as source:
                    expected = ValueConstraintError if isinstance(failure, SourceError) else type(
                        failure,
                    )
                    with self.subTest(failure=type(failure)), self.assertRaises(expected) as raised:
                        await source.fetch(None)
                    if isinstance(failure, SourceError):
                        self.assertIsNone(raised.exception.__cause__)
                        self.assertTrue(raised.exception.__suppress_context__)
                    else:
                        self.assertIs(raised.exception, failure)


class PolymarketTagOrderingTests(TestCase):
    def test_raises_genuine_validation_error_when_match_precedes_malformed_tag(self) -> None:
        """Given a match before bad data; When validating a collection; Then validate all tags."""
        tags: JsonValue = [{"id": "21"}, {"id": None}]

        with self.assertRaises(ValidationError) as raised:
            has_excluded_tag(tags, frozenset({"21"}))

        self.assertEqual(raised.exception.errors()[0]["loc"], (1, "id"))

    def test_validates_later_collection_when_earlier_event_matches(self) -> None:
        """Given a match before malformed tags; When preparing; Then surface validation."""
        parents: JsonValue = [
            {**event("excluded"), "tags": [{"id": "21"}]},
            {**event("malformed"), "tags": [{"id": None}]},
        ]

        with self.assertRaises(ValidationError) as raised:
            prepare_page(
                parents, now=datetime(2026, 11, 26, tzinfo=UTC),
                exclude_tag_ids=frozenset({"21"}),
            )

        self.assertEqual(raised.exception.errors()[0]["loc"], (0, "id"))

    def test_validates_core_first_when_original_page_is_invalid(self) -> None:
        """Given invalid original core and excluded tags; When preparing; Then never check tags."""
        tagged: dict[str, JsonValue] = {**event("same"), "tags": [{"id": "21"}]}
        pages: tuple[JsonValue, ...] = (
            [tagged, *[event(str(index)) for index in range(10)]], [tagged, tagged],
            [tagged, {"id": ""}], [tagged, {"id": "bad", "title": " "}],
            [tagged, {"id": "bad", "title": 7}],
        )
        for page in pages:
            with self.subTest(page=page), patch.object(
                PolymarketTagCollection, "model_validate", side_effect=AssertionError("tag-first"),
            ) as tags:
                with self.assertRaises(ValidationError):
                    prepare_page(
                        page, now=datetime(2026, 11, 26, tzinfo=UTC),
                        exclude_tag_ids=frozenset({"21"}),
                    )
                tags.assert_not_called()

    def test_skips_optional_parsing_when_valid_tag_match_rejects_page(self) -> None:
        """Given bad optional data and excluded tags; When preparing; Then skip details."""
        parents: JsonValue = [fallback_parent(), {**event("excluded"), "tags": [{"id": "21"}]}]
        with (
            patch.object(PolymarketHeader, "model_validate", wraps=(
                PolymarketHeader.model_validate
            )) as optional,
            self.assertRaises(SourceError) as raised,
        ):
            prepare_page(
                parents, now=datetime(2026, 11, 26, tzinfo=UTC),
                exclude_tag_ids=frozenset({"21"}),
            )
        self.assertEqual(raised.exception.code, "mapping")
        optional.assert_not_called()
