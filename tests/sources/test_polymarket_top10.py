import hashlib
import json
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import call, patch
from urllib.parse import parse_qs, parse_qsl

from relay_engine.domain.models import TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_date_fixture import date_parent
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import digest_text


class PolymarketTop10Tests(IsolatedAsyncioTestCase):
    async def test_shares_one_time_when_decoded_page_has_multiple_date_parents(self) -> None:
        """Given midnight expiry; When fetched twice; Then each page uses one aware clock value."""
        early = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
        late = datetime(2027, 1, 1, tzinfo=UTC)
        parent = date_parent(("2026-12-30 UTC", "2026-12-31 UTC"))
        with https_server() as server:
            async with polymarket_source(server) as source:
                with patch("relay_engine.sources.polymarket_top10.datetime") as clock:
                    clock.now.side_effect = (early, late)
                    batches = []
                    for _ in range(2):
                        server.enqueue(response([parent, {**parent, "id": "second"}]))
                        batches.append(await source.fetch(None))
                    self.assertEqual(clock.now.call_args_list, [call(UTC), call(UTC)])
        self.assertEqual(digest_text(batches[0]).count("— 20.00%"), 2)
        self.assertEqual(
            digest_text(batches[1]),
            "Polymarket · TOP 10\n\n01 · Signal deadlines "
            "(https://polymarket.com/event/signal-arrival)\nVol：120.5 · Mkts：0/2\n\n"
            "02 · Signal deadlines (https://polymarket.com/event/signal-arrival)\n"
            "Vol：120.5 · Mkts：0/2",
        )

    async def test_emits_complete_parent_digest_when_baseline_is_missing(self) -> None:
        """Given nested markets and inverse volumes; When fetched; Then preserve parent order."""
        first, second = event("2", "First parent"), event("1", "Second parent")
        first["volume24hr"] = 1
        second["volume24hr"] = 999
        first["markets"] = [{"id": "child", "title": "Never flatten this"}]
        with https_server() as server:
            server.enqueue(response([first, second]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
            request = server.records.get_nowait()
        self.assertEqual(request.path, "/events")
        self.assertEqual(parse_qs(request.query), {
            "active": ["true"], "closed": ["false"], "archived": ["false"],
            "order": ["volume24hr"], "ascending": ["false"], "limit": ["10"], "offset": ["0"],
        })
        signature = hashlib.sha256(b'["2","1"]').hexdigest()
        self.assertEqual(batch.checkpoint, {
            "version": 1, "last_signature": signature, "revision": 1,
        })
        self.assertTrue(batch.has_checkpoint)
        self.assertEqual(len(batch.events), 1)
        self.assertEqual(batch.events[0].external_id, f"polymarket-top10:v1:1:{signature}")
        content = batch.events[0].content
        assert isinstance(content, TextContent)
        self.assertLess(content.text.index("First parent"), content.text.index("Second parent"))
        self.assertEqual(content.text.split("\n\n")[1:], [
            "01 · First parent (https://polymarket.com/event/event-2)\nVol：1 · Mkts：0/1",
            "02 · Second parent (https://polymarket.com/event/event-1)\nVol：999 · Mkts：0/0",
        ])
        self.assertNotIn("Never flatten this", content.text)

    async def test_suppresses_metadata_when_ordered_ids_are_unchanged(self) -> None:
        """Given a durable baseline; When only metadata changes; Then emit and advance nothing."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                baseline = await source.fetch(None)
                server.enqueue(response([{
                    "id": "1", "title": "Changed title", "volume24hr": 900, "slug": "changed",
                }]))
                batch = await source.fetch(baseline.checkpoint)
        self.assertEqual(batch.events, ())
        self.assertFalse(batch.has_checkpoint)
        self.assertIsNone(batch.checkpoint)

    async def test_emits_new_occurrences_when_order_or_membership_changes(self) -> None:
        """Given A-B-A and a replacement; When fetched; Then revise each changed observation."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                batches = []
                checkpoint = None
                for ids in (("1", "2"), ("2", "1"), ("1", "2"), ("1", "3")):
                    server.enqueue(response([event(identifier) for identifier in ids]))
                    batch = await source.fetch(checkpoint)
                    batches.append(batch)
                    checkpoint = batch.checkpoint
        for revision, (batch, ids) in enumerate(zip(
            batches, (("1", "2"), ("2", "1"), ("1", "2"), ("1", "3")), strict=True,
        ), 1):
            signature = hashlib.sha256(
                json.dumps(list(ids), separators=(",", ":")).encode(),
            ).hexdigest()
            self.assertEqual(batch.events[0].external_id,
                             f"polymarket-top10:v1:{revision}:{signature}")
        self.assertNotEqual(batches[0].events[0].external_id, batches[2].events[0].external_id)

    async def test_repeats_identity_when_same_durable_checkpoint_is_retried(self) -> None:
        """Given an uncommitted observation; When retried; Then derive the same occurrence ID."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                before = await source.fetch(None)
                repeated = []
                for _ in range(2):
                    server.enqueue(response([event("2")]))
                    repeated.append(await source.fetch(before.checkpoint))
        self.assertEqual(repeated[0], repeated[1])

    async def test_emits_explicit_empty_digest_when_list_becomes_empty(self) -> None:
        """Given an available empty list; When first observed; Then commit an explicit digest."""
        with https_server() as server:
            for top_n in (10, 20, 100):
                with self.subTest(top_n=top_n):
                    async with polymarket_source(server, PolymarketSettings(top_n=top_n)) as source:
                        server.enqueue(response([]))
                        batch = await source.fetch(None)
                        server.enqueue(response([]))
                        unchanged = await source.fetch(batch.checkpoint)
                    self.assertEqual(digest_text(batch),
                                     f"Polymarket · TOP {top_n}\n\n"
                                     "No active events available.")
                    self.assertEqual(batch.events[0].external_id,
                                     "polymarket-top10:v1:1:" + hashlib.sha256(b"[]").hexdigest())
                    self.assertEqual(unchanged.events, ())
                    self.assertFalse(unchanged.has_checkpoint)

    async def test_accepts_full_list_when_optional_metadata_is_unavailable(self) -> None:
        """Given a configured full page; When fetched; Then rank all parents in response order."""
        with https_server() as server:
            for top_n in (10, 20, 100):
                with self.subTest(top_n=top_n):
                    identifiers = [str(index) for index in reversed(range(top_n))]
                    server.enqueue(response([{"id": identifier, "title": None}
                                             for identifier in identifiers]))
                    async with polymarket_source(server, PolymarketSettings(top_n=top_n)) as source:
                        batch = await source.fetch(None)
                    request = server.records.get_nowait()
                    self.assertEqual(request.path, "/events")
                    self.assertEqual(parse_qsl(request.query), [
                        ("active", "true"), ("closed", "false"), ("archived", "false"),
                        ("order", "volume24hr"), ("ascending", "false"),
                        ("limit", str(top_n)), ("offset", "0"),
                    ])
                    self.assertEqual(len(batch.events), 1)
                    self.assertEqual(digest_text(batch).split("\n\n"), [
                        f"Polymarket · TOP {top_n}",
                        *(f"{rank:02d} · Event {identifier}\nMkts：0/0"
                          for rank, identifier in enumerate(identifiers, 1)),
                    ])
                    signature = hashlib.sha256(json.dumps(
                        identifiers, separators=(",", ":"),
                    ).encode()).hexdigest()
                    self.assertEqual(batch.checkpoint, {
                        "version": 1, "last_signature": signature, "revision": 1,
                    })
                    self.assertEqual(batch.events[0].external_id,
                                     f"polymarket-top10:v1:1:{signature}")

    async def test_suppresses_observation_when_only_configured_top_n_changes(self) -> None:
        # Given the same short page and a durable default-ten baseline.
        with https_server() as server:
            parents = [event("2"), event("1")]
            server.enqueue(response(parents))
            async with polymarket_source(server) as source:
                baseline = await source.fetch(None)
            for top_n in (20, 100):
                with self.subTest(top_n=top_n):
                    server.enqueue(response(parents))
                    async with polymarket_source(server, PolymarketSettings(top_n=top_n)) as source:
                        # When only the configured limit and header would change.
                        batch = await source.fetch(baseline.checkpoint)
                    # Then the ordered-ID baseline suppresses events and checkpoint progress.
                    self.assertEqual(batch.events, ())
                    self.assertFalse(batch.has_checkpoint)
                    self.assertIsNone(batch.checkpoint)

    async def test_emits_empty_transition_when_previous_observation_was_populated(self) -> None:
        """Given a populated baseline; When the list empties; Then emit one new empty digest."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                baseline = await source.fetch(None)
                server.enqueue(response([]))
                empty = await source.fetch(baseline.checkpoint)
        self.assertEqual(empty.checkpoint, {
            "version": 1, "last_signature": hashlib.sha256(b"[]").hexdigest(), "revision": 2,
        })
        content = empty.events[0].content
        assert isinstance(content, TextContent)
        self.assertIn("No active events", content.text)

    async def test_hashes_utf8_ids_when_upstream_ids_contain_unicode(self) -> None:
        """Given a Unicode parent ID; When hashed; Then use compact UTF-8 without ASCII escapes."""
        identifier = "\u00e9"
        with https_server() as server:
            server.enqueue(response([{"id": identifier}]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        signature = hashlib.sha256('["\u00e9"]'.encode("utf-8")).hexdigest()
        self.assertEqual(batch.events[0].external_id, f"polymarket-top10:v1:1:{signature}")
