import hashlib
import json
import re
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.models import (
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
    TextPresentation,
    TextSpan,
)
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_date_fixture import date_parent
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    digest_text,
    option_market,
    quoted_market,
)


class PolymarketSummaryBudgetTests(IsolatedAsyncioTestCase):
    async def test_keeps_digest_bounded_when_unknown_has_many_quoted_children(self) -> None:
        """Given hundreds of complete questions; When fetched; Then show the first three ties."""
        markets: list[JsonValue] = [
            quoted_market(str(index), f"Will signal {index} arrive?", ("0.99", "0.01"))
            for index in range(200)
        ]
        parent: WireObject = {**binary_parent(), "markets": markets}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 500 * 10)
        self.assertEqual(
            re.findall(r"Will signal \d+ arrive\?", text),
            ["Will signal 0 arrive?", "Will signal 1 arrive?", "Will signal 2 arrive?"],
        )
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["99.00%"] * 3)

    async def test_limits_option_markets_when_categorical_group_has_many_quotes(self) -> None:
        """Given eight eligible options; When fetched; Then keep the three highest Yes quotes."""
        parent = categorical_parent([
            option_market(str(index), f"Color {index}", (f"0.{index}", f"0.{10 - index}"))
            for index in range(1, 9)
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(re.findall(r"Color \d+", text), ["Color 8", "Color 7", "Color 6"])
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["80.00%", "70.00%", "60.00%"])
        self.assertEqual(text.count("%"), 3)

    async def test_reserves_all_titles_when_utf8_details_exceed_remaining_budget(self) -> None:
        # Given complete UTF-8 title bases and detail blocks larger than the remaining space.
        with https_server() as server:
            for top_n in (10, 100):
                with self.subTest(top_n=top_n):
                    settings = PolymarketSettings(top_n=top_n)
                    identifiers = (("9", "1", "8", "2", "7", "3", "6", "4", "5", "0")
                                   if top_n == 10 else tuple(str(index) for index in range(100)))
                    parents: list[WireObject] = []
                    expected = []
                    for rank, identifier in enumerate(identifiers, 1):
                        title = identifier + ":" + "\u6bd4\u8d5b" * 60
                        slug = "signal-arrival" if top_n == 10 else identifier
                        parents.append({
                            **binary_parent(), "markets": [
                                {**quoted_market(question="\u4fe1\u53f7" * (500 * top_n // 6)),
                                 "outcomes": ["Up", "Down"]},
                            ],
                            "id": identifier, "title": title, "slug": slug,
                            "volume24hr": 1000 - rank,
                        })
                        expected.append(f"{rank:02d} · {title} (https://polymarket.com/event/{slug})")
                    server.enqueue(response(parents))
                    # When all configured parents compete for their shared text budget.
                    async with polymarket_source(server, settings) as source:
                        batch = await source.fetch(None)
                    # Then every complete title survives while optional blocks are omitted whole.
                    text = digest_text(batch)
                    self.assertLessEqual(len(text.encode("utf-8")), 500 * top_n)
                    self.assertEqual(text.split("\n\n")[1:], expected)

    async def test_drops_whole_block_when_one_question_exceeds_plaintext_budget(self) -> None:
        """Given an oversized question and a healthy sibling; When fetched; Then omit the block."""
        parent: WireObject = {
            **binary_parent(), "id": "long", "title": "Long question", "markets": [
            {**quoted_market(question="Complete question " + "\u4fe1\u53f7" * 1100),
             "outcomes": ["Up", "Down"]},
        ]}
        with https_server() as server:
            server.enqueue(response([parent, binary_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 500 * 10)
        first, healthy = text.split("02 · Signal arrival", 1)
        self.assertEqual(first.split("\n\n")[1:], [
            "01 · Long question (https://polymarket.com/event/signal-arrival)", "",
        ])
        self.assertNotIn("Complete question ", text)
        self.assertIn("— 25.50%", healthy)

    async def test_drops_details_when_caller_cap_fits_only_the_base(self) -> None:
        # Given caller caps measured from complete one-parent or hundred-parent bases.
        with https_server() as server:
            for top_n, count in ((10, 1), (100, 100)):
                parents = [{**binary_parent(), "id": str(index),
                            "slug": "signal-arrival" if top_n == 10 else str(index)}
                           for index in range(count)]
                server.enqueue(response([{**parent, "markets": []} for parent in parents]))
                async with polymarket_source(server, PolymarketSettings(top_n=top_n)) as source:
                    base = await source.fetch(None)
                presentation = TextPresentation(spans=(
                    TextSpan(text=f"Polymarket · TOP {top_n}", bold=True),
                    *(span for rank, parent in enumerate(parents, 1) for span in (
                        TextSpan(text=f"\n\n{rank:02d} · "),
                        TextSpan(text="Signal arrival", bold=True,
                                 url=f"https://polymarket.com/event/{parent['slug']}"),
                    )),
                ))
                base = SourceBatch(events=(SourceEvent(
                    external_id=base.events[0].external_id,
                    content=TextContent(text=presentation.render_text(), presentation=presentation),
                ),))
                cap = len(base.events[0].model_dump_json().encode("utf-8"))
                for extra in (0, 1):
                    with self.subTest(top_n=top_n, extra=extra):
                        server.enqueue(response(parents))
                        async with polymarket_source(server, PolymarketSettings(
                            top_n=top_n, max_event_bytes=cap - extra,
                        )) as source:
                            # When details or one missing serialized byte prevent admission.
                            if extra:
                                with self.assertRaises(SourceError) as raised:
                                    await source.fetch(None)
                                # Then no partial or split event escapes the caller cap.
                                self.assertEqual(raised.exception.code, "limit")
                            else:
                                batch = await source.fetch(None)
                                # Then exact-fit bases survive with every optional block omitted.
                                self.assertEqual(batch.events[0].content, base.events[0].content)
                                self.assertEqual(len(batch.events), 1)
                                self.assertEqual(
                                    len(batch.events[0].model_dump_json().encode()), cap,
                                )

    async def test_bounds_complete_hundred_rows_when_text_reaches_configured_product(self) -> None:
        # Given a hundred-row title-only base fitting its product or exceeding it by one byte.
        budget = 500 * 100
        titles = ["\u754c" * 10 for _ in range(100)]
        lines = [f"{rank:02d} · {title}" for rank, title in enumerate(titles, 1)]
        size = len("\n\n".join(["Polymarket · TOP 100", *lines]).encode())
        titles[0] += "x" * (budget - size)
        with https_server() as server:
            for extra in (0, 1):
                with self.subTest(extra=extra):
                    selected = [titles[0] + "x" * extra, *titles[1:]]
                    server.enqueue(response([{"id": str(index), "title": title}
                                             for index, title in enumerate(selected)]))
                    async with polymarket_source(server, PolymarketSettings(top_n=100)) as source:
                        # When rendering the entire response under the configured plaintext cap.
                        if extra:
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                            # Then the oversized base is rejected rather than truncated or split.
                            self.assertEqual(raised.exception.code, "limit")
                        else:
                            batch = await source.fetch(None)
                            # Then every original title and all hundred ranks fit in one event.
                            self.assertEqual(len(batch.events), 1)
                            self.assertEqual(len(digest_text(batch).encode()), budget)
                            self.assertEqual(digest_text(batch).split("\n\n")[1:], [
                                f"{rank:02d} · {title}" for rank, title in enumerate(selected, 1)
                            ])

    async def test_rejects_limit_when_title_base_alone_exceeds_caller_cap(self) -> None:
        """Given a complete title larger than the caller cap; When fetched; Then fail, never cut."""
        with https_server() as server:
            server.enqueue(response([event("large-core", "Full title " + "x" * 1000)]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=250)) as source:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
        self.assertEqual(raised.exception.code, "limit")

    async def test_preserves_v1_occurrence_identity_when_selected_summary_changes(self) -> None:
        """Given one durable baseline; When detail kinds change on replay; Then keep the v1 ID."""
        checkpoint: dict[str, JsonValue] = {
            "version": 1, "last_signature": hashlib.sha256(b'["prior"]').hexdigest(),
            "revision": 4,
        }
        ids = ["binary", "unclassified"]
        signature = hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()
        parents: tuple[WireObject, ...] = (
            binary_parent(),
            {**binary_parent(), "markets": [quoted_market(prices=("0.3", "0.7"))]},
            {**categorical_parent([
                option_market("red", "Red", ("0.6", "0.4")),
                option_market("blue", "Blue", ("0.4", "0.6")),
            ]), "id": "binary"},
            {**date_parent(), "id": "binary"},
        )
        with (https_server() as server,
              patch("relay_engine.sources.polymarket_top10.datetime") as clock):
            clock.now.return_value = datetime(2026, 12, 31, 12, tzinfo=UTC)
            async with polymarket_source(server) as source:
                for parent in parents:
                    with self.subTest(parent=parent["title"]):
                        server.enqueue(response([parent, event("unclassified")]))
                        batch = await source.fetch(checkpoint)
                        self.assertTrue(batch.has_checkpoint)
                        self.assertEqual(batch.checkpoint, {
                            "version": 1, "last_signature": signature, "revision": 5,
                        })
                        self.assertEqual(batch.events[0].external_id,
                                         f"polymarket-top10:v1:5:{signature}")

    async def test_suppresses_observation_when_only_price_kind_or_date_nodes_change(self) -> None:
        """Given unchanged IDs; When displayed details change; Then emit and advance nothing."""
        early = datetime(2026, 12, 31, 12, tzinfo=UTC)
        late = datetime(2027, 1, 1, tzinfo=UTC)
        dates = date_parent((
            "2026-12-31 UTC", "2027-01-01 UTC", "2027-01-02 UTC", "2027-01-03 UTC",
        ))
        category = categorical_parent([
            option_market("red", "Red", ("0.6", "0.4")),
            option_market("blue", "Blue", ("0.4", "0.6")),
        ])
        cases: tuple[tuple[str, WireObject, WireObject, datetime], ...] = (
            ("price", binary_parent(),
             {**binary_parent(), "markets": [quoted_market(prices=("0.9", "0.1"))]}, early),
            ("kind", {**category, "markets": [quoted_market()]}, category, early),
            ("date nodes", dates, dates, late),
        )
        with (https_server() as server,
              patch("relay_engine.sources.polymarket_top10.datetime") as clock):
            async with polymarket_source(server) as source:
                for label, before, after, observed_at in cases:
                    with self.subTest(change=label):
                        clock.now.return_value = early
                        server.enqueue(response([before]))
                        baseline = await source.fetch(None)
                        clock.now.return_value = observed_at
                        server.enqueue(response([after]))
                        changed = await source.fetch(None)
                        self.assertNotEqual(digest_text(changed), digest_text(baseline))
                        server.enqueue(response([after]))
                        batch = await source.fetch(baseline.checkpoint)
                        self.assertEqual(batch.events, ())
                        self.assertFalse(batch.has_checkpoint)
                        self.assertIsNone(batch.checkpoint)
