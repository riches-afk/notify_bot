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
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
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

    async def test_reserves_all_ten_titles_when_utf8_details_exceed_remaining_budget(self) -> None:
        """Given long Chinese titles and detail blocks; When fetched; Then preserve every base."""
        identifiers = ("9", "1", "8", "2", "7", "3", "6", "4", "5", "0")
        parents: list[WireObject] = []
        expected = []
        for rank, identifier in enumerate(identifiers, 1):
            title = identifier + ":" + "\u6bd4\u8d5b" * 80
            parents.append({
                **binary_parent(), "markets": [
                    {**quoted_market(question="\u4fe1\u53f7" * 350), "outcomes": ["Up", "Down"]},
                ],
                "id": identifier, "title": title, "volume24hr": 1000 - rank,
            })
            expected.append(f"{rank:02d} · {title} (https://polymarket.com/event/signal-arrival)")
        with https_server() as server:
            server.enqueue(response(parents))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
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
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
        first, healthy = text.split("02 · Signal arrival", 1)
        self.assertEqual(first.split("\n\n")[1:], [
            "01 · Long question (https://polymarket.com/event/signal-arrival)", "",
        ])
        self.assertNotIn("Complete question ", text)
        self.assertIn("— 25.50%", healthy)

    async def test_drops_details_when_caller_cap_fits_only_the_base(self) -> None:
        """Given a cap measured on the same core; When detail is added; Then fit title-only."""
        parent = binary_parent()
        with https_server() as server:
            server.enqueue(response([{**parent, "markets": []}]))
            async with polymarket_source(server) as source:
                base = await source.fetch(None)
            presentation = TextPresentation(spans=(
                TextSpan(text="Polymarket · TOP 10", bold=True), TextSpan(text="\n\n01 · "),
                TextSpan(text="Signal arrival", bold=True,
                         url="https://polymarket.com/event/signal-arrival"),
            ))
            base = SourceBatch(events=(SourceEvent(
                external_id=base.events[0].external_id,
                content=TextContent(text=presentation.render_text(), presentation=presentation),
            ),))
            cap = len(base.events[0].model_dump_json().encode("utf-8"))
            server.enqueue(response([parent]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        self.assertEqual(batch.events[0].content, base.events[0].content)
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)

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
