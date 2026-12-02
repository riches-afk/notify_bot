import hashlib
import json
from datetime import UTC, datetime
from typing import Final
from unittest import IsolatedAsyncioTestCase, TestCase
from urllib.parse import parse_qsl

import httpx

from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings, observation_batch
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import binary_parent, digest_text

POLICY: Final = frozenset({"100639", "21", "1"})
HEADER: Final = "Polymarket · TOP 10"
BASE_QUERY: Final = [
    ("active", "true"), ("closed", "false"), ("archived", "false"),
    ("order", "volume24hr"), ("ascending", "false"), ("limit", "10"), ("offset", "0"),
]


class PolymarketTagFilterTests(IsolatedAsyncioTestCase):
    async def test_retains_order_when_filtered_https_page_is_full_short_or_empty(self) -> None:
        """Given eligible ranked IDs; When Top N and tags combine; Then retain the whole page."""
        identifiers = ("2", "4", "6", "8", "10", "11", "12", "13", "14", "15",
                       *(str(index) for index in range(16, 106)))
        original_ten = tuple(str(index) for index in range(1, 11))
        self.assertEqual(set(identifiers[:10]) - set(original_ten),
                         {"11", "12", "13", "14", "15"})
        for top_n, count in ((10, 10), (10, 3), (10, 0), (20, 20), (100, 100),
                             (20, 3), (100, 3), (20, 0), (100, 0)):
            with self.subTest(top_n=top_n, count=count), https_server() as server:
                selected = identifiers[:count]
                server.enqueue(response([
                    {**event(identifier, identifier if count == 100 else "Eligible " + identifier),
                     "slug": identifier if count == 100 else "event-" + identifier,
                     "tags": [{"id": "9"}], "volume24hr": None if count == 100 else rank}
                    for rank, identifier in enumerate(selected)
                ]))
                async with polymarket_source(
                    server, PolymarketSettings(top_n=top_n), exclude_tag_ids=POLICY,
                ) as source:
                    batch = await source.fetch(None)
                self.assertEqual(server.records.qsize(), 1)
                request = server.records.get_nowait()
                self.assertEqual(request.path, "/events")
                expected_query = [(key, str(top_n) if key == "limit" else value)
                                  for key, value in BASE_QUERY]
                self.assertEqual(parse_qsl(request.query), expected_query + [
                    ("exclude_tag_id", "1"), ("exclude_tag_id", "21"),
                    ("exclude_tag_id", "100639"),
                ])
                lines = [
                    f"{rank:02d} · {identifier} (https://polymarket.com/event/{identifier})\nMkts：0/0"
                    if count == 100 else
                    f"{rank:02d} · Eligible {identifier} "
                    f"(https://polymarket.com/event/event-{identifier})\n"
                    f"Vol：{rank - 1} · Mkts：0/0"
                    for rank, identifier in enumerate(selected, 1)
                ]
                self.assertEqual(digest_text(batch), "\n\n".join([
                    f"Polymarket · TOP {top_n}",
                    *(lines or ["No matching active events available."]),
                ]))
                signature = hashlib.sha256(json.dumps(
                    list(selected), separators=(",", ":"),
                ).encode()).hexdigest()
                self.assertEqual(batch.checkpoint, {
                    "version": 1, "last_signature": signature, "revision": 1,
                })
                self.assertEqual(batch.events[0].external_id,
                                 f"polymarket-top10:v1:1:{signature}")

    async def test_excludes_before_prefix_when_catalog_handler_receives_policy(self) -> None:
        """Given a synthetic ranked catalog; When queried; Then filter before selecting ten."""
        catalog = (
            ("a", "1"), ("b", "9"), ("c", "21"), ("d", "9"), ("e", "100639"),
            ("f", "9"), ("g", "1"), ("h", "9"), ("i", "21"), ("j", "9"),
            ("k", "9"), ("l", "9"), ("m", "9"), ("n", "9"), ("o", "9"), ("p", "9"),
        )
        requests: list[httpx.Request] = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            excluded = set(request.url.params.get_list("exclude_tag_id"))
            eligible = [(identifier, tag) for identifier, tag in catalog if tag not in excluded]
            page = eligible[:int(request.url.params["limit"])]
            return httpx.Response(200, json=[
                {**event(identifier, "Catalog " + identifier), "tags": [{"id": tag}]}
                for identifier, tag in page
            ])

        source = PolymarketTop10Source(
            PolymarketSettings(), exclude_tag_ids=POLICY,
            client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handle), trust_env=False,
            ),
        )
        self.addAsyncCleanup(source.aclose)

        batch = await source.fetch(None)

        expected = ("b", "d", "f", "h", "j", "k", "l", "m", "n", "o")
        self.assertEqual(len(requests), 1)
        self.assertEqual(digest_text(batch).split("\n\n"), [
            HEADER,
            *(f"{rank:02d} · Catalog {identifier} "
              f"(https://polymarket.com/event/event-{identifier})\nVol：12.5 · Mkts：0/0"
              for rank, identifier in enumerate(expected, 1)),
        ])
        signature = hashlib.sha256(b'["b","d","f","h","j","k","l","m","n","o"]').hexdigest()
        self.assertEqual(batch.events[0].external_id, f"polymarket-top10:v1:1:{signature}")

    async def test_preserves_legacy_query_and_text_when_policy_is_omitted_or_empty(self) -> None:
        """Given omitted or empty exclusions; When fetched; Then preserve exact legacy output."""
        with https_server() as server:
            for explicit in (False, True):
                for populated in (False, True):
                    with self.subTest(explicit=explicit, populated=populated):
                        server.enqueue(response([event("legacy", "Original title")] if populated
                                                else []))
                        context = (polymarket_source(server, exclude_tag_ids=frozenset())
                                   if explicit else polymarket_source(server))
                        async with context as source:
                            batch = await source.fetch(None)
                        self.assertEqual(server.records.qsize(), 1)
                        self.assertEqual(parse_qsl(server.records.get_nowait().query), BASE_QUERY)
                        self.assertEqual(digest_text(batch), "Polymarket · TOP 10\n\n" + (
                            "01 · Original title (https://polymarket.com/event/event-legacy)\n"
                            "Vol：12.5 · Mkts：0/0" if populated else "No active events available."
                        ))

    async def test_ignores_malformed_tags_when_policy_is_disabled(self) -> None:
        """Given malformed unused tags; When exclusions are disabled; Then retain legacy parsing."""
        malformed: tuple[JsonValue, ...] = ("private-tags", {}, [None], [{"id": 1}])
        with https_server() as server:
            async with polymarket_source(server) as source:
                for tags in malformed:
                    with self.subTest(tags=tags):
                        server.enqueue(response([{**event("legacy"), "tags": tags}]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch),
                                         "Polymarket · TOP 10\n\n01 · Parent event "
                                         "(https://polymarket.com/event/event-legacy)\n"
                                         "Vol：12.5 · Mkts：0/0")


class PolymarketTagBudgetTests(TestCase):
    def test_rejects_complete_titles_when_title_links_exceed_text_budget(self) -> None:
        """Given ten oversized linked titles; When rendered under either policy; Then reject."""
        page = prepare_page(
            [event(str(index), "x" * 592) for index in range(10)],
            now=datetime(2026, 11, 26, tzinfo=UTC),
        )
        for enabled in (False, True):
            with self.subTest(enabled=enabled), self.assertRaises(SourceError) as raised:
                observation_batch(page, None, MAX_EVENT_BYTES, tag_filter_enabled=enabled)
            self.assertEqual(raised.exception.code, "limit")

    def test_rejects_complete_event_when_linked_titles_exceed_serialized_budget(self) -> None:
        """Given a cap one byte below the linked base; When rendered; Then reject the event."""
        page = prepare_page([{"id": "1", "title": "Full title", "markets": {}}],
                            now=datetime(2026, 11, 26, tzinfo=UTC))
        legacy = observation_batch(page, None, MAX_EVENT_BYTES)
        cap = len(legacy.events[0].model_dump_json().encode())

        with self.assertRaises(SourceError) as raised:
            observation_batch(page, None, cap - 1, tag_filter_enabled=True)

        self.assertEqual(raised.exception.code, "limit")

    def test_preserves_optional_block_when_tag_policy_uses_the_same_compact_header(self) -> None:
        """Given a cap fitting unfiltered details; When enabled; Then preserve the same content."""
        page = prepare_page([binary_parent()], now=datetime(2026, 11, 26, tzinfo=UTC))
        legacy = observation_batch(page, None, MAX_EVENT_BYTES)
        cap = len(legacy.events[0].model_dump_json().encode())
        self.assertIn("— 25.50%", digest_text(legacy))

        batch = observation_batch(page, None, cap, tag_filter_enabled=True)

        self.assertEqual(batch.events[0].content, legacy.events[0].content)
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode()), cap)
