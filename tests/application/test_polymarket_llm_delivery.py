import json
from hashlib import sha256

from relay_engine.domain.models import (
    JsonValue,
    SourceEvent,
    TextContent,
    TextPresentation,
    TextSpan,
)
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_llm_delivery_data import (
    ALEX_QUESTION,
    CAMILLE_QUESTION,
    CHECKPOINT,
    COMPACT_TEXT,
    IDENTITY,
    ORIGINAL_TEXT,
    PARENT_TITLE,
    election_page,
)
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_fixture import response
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


class PolymarketLlmDeliveryTests(PolymarketLlmDeliveryFixture):
    async def test_delivers_compact_text_when_each_default_native_opener_polls(self) -> None:
        # Given a real TLS origin and original child ordinals selected in order 7, 2.
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.path = self.root / f"native-{streaming}.db"
                self.settings = SqliteSettings(self.path)
                before = len(self.service.calls)
                parsed = self.configure()
                self.server.enqueue(response(election_page()))
                async with self.scope(parsed, streaming=streaming) as session:
                    self.assertEqual(len(self.service.calls), before)
                    self.assertFalse(self.scheduler.started.is_set())
                    # When the installed native callback runs through SourceRunner and routing.
                    await self.poll()
                    request = await self.deliver(session)
                    checkpoint = await session.repository.get_checkpoint("feed")
                # Then exact local quotes, links, counts and v1 metadata survive shortening.
                self.assertEqual(checkpoint, CHECKPOINT)
                self.assert_durable(request, COMPACT_TEXT, identity=IDENTITY)
                self.assert_counts(1, 1)
                self.assertEqual(len(self.service.calls), before + 1)
                prompt, system, node = self.service.calls[-1]
                self.assertEqual(node, "summary")
                self.assertIsNotNone(system)
                document = json.loads(prompt)
                self.assertEqual(document, {
                    "title": PARENT_TITLE, "markets": [
                        {"id": 7, "label": CAMILLE_QUESTION},
                        {"id": 2, "label": ALEX_QUESTION},
                    ],
                })
                self.assertEqual([item.code for item in self.reports.items], ["poll_ok"])
                self.reports.items.clear()
        self.assertEqual(self.server.records.qsize(), 2)
        self.assertTrue(all(client.closed for client in self.clients.clients))

    async def test_delivers_exact_original_when_reply_validation_or_execution_fails(self) -> None:
        # Given recoverable failures after a valid original observation is available.
        from relay_engine.domain.llm import LlmError

        cases = ("json", "correspondence", "incomplete", "provider")
        for case in cases:
            with self.subTest(case=case):
                self.path = self.root / f"fallback-{case}.db"
                self.settings = SqliteSettings(self.path)
                self.service.complete_reply = case != "incomplete"
                self.service.finish_reason = "length" if case == "incomplete" else "stop"
                self.service.error = (LlmError(
                    code="rate_limited", status_code=429,
                ) if case == "provider" else None)
                self.service.text = ("private-output-canary{" if case == "json" else json.dumps({
                    "title": "Election", "markets": [],
                }))
                before = len(self.service.calls)
                self.server.enqueue(response(election_page()))
                # When the real binder chooses a whole-summary fallback and commits it.
                async with self.scope(self.configure()) as session:
                    await self.poll()
                    request = await self.deliver(session)
                    checkpoint = await session.repository.get_checkpoint("feed")
                # Then the exact original reaches SQLite and destination without repair inference.
                self.assert_durable(request, ORIGINAL_TEXT, identity=IDENTITY)
                self.assertEqual(checkpoint, CHECKPOINT)
                self.assertEqual(len(self.service.calls), before + 1)
                self.assertEqual([item.code for item in self.reports.items], [
                    "summary_shortening_fallback", "poll_ok",
                ])
                report = self.reports.items[0]
                assert report.detail is not None
                self.assertEqual(report.detail.failure_code, {
                    "json": "invalid_json", "correspondence": "item_mismatch",
                    "incomplete": "incomplete_reply", "provider": "llm_error",
                }[case])
                self.assert_counts(1, 1)
                self.reports.items.clear()

    async def test_delivers_original_when_candidate_exceeds_stricter_caller_cap(self) -> None:
        # Given an original fitting the caller cap exactly, with a larger engine limit.
        text = "Polymarket · TOP 10\n\n01 · " + "x" * 80
        signature = sha256(b'["bounded"]').hexdigest()
        identity = f"polymarket-top10:v1:1:{signature}"
        original = SourceEvent(external_id=identity, content=TextContent(
            text=text, presentation=TextPresentation(spans=(
                TextSpan(text="Polymarket · TOP 10", bold=True), TextSpan(text="\n\n01 · "),
                TextSpan(text="x" * 80, bold=True),
            )),
        ))
        cap = len(original.model_dump_json().encode("utf-8"))
        self.service.text = json.dumps({"title": '"' * 80, "markets": []})
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.path = self.root / f"caller-cap-{streaming}.db"
                self.settings = SqliteSettings(self.path, max_event_bytes=cap)
                self.server.enqueue(response([{"id": "bounded", "title": "x" * 80}]))
                # When equal-length title quoting expands the serialized candidate.
                async with self.scope(self.configure(), streaming=streaming) as session:
                    await self.poll()
                    request = await self.deliver(session)
                    checkpoint = await session.repository.get_checkpoint("feed")
                # Then exact-original fallback is delivered and advances the durable baseline.
                self.assert_durable(request, text, identity=identity)
                self.assertEqual(checkpoint, {
                    "version": 1, "last_signature": signature, "revision": 1,
                })
                self.assertEqual([item.code for item in self.reports.items], [
                    "summary_shortening_fallback", "poll_ok",
                ])
                detail = self.reports.items[0].detail
                assert detail is not None
                self.assertEqual(detail.failure_code, "render_limit")
                self.reports.items.clear()

    async def test_delivers_missing_details_when_shortening_frees_either_budget(self) -> None:
        # Given selected detail blocks exceeding the original text or serialized event budget.
        for text_budget in (False, True):
            with self.subTest(text_budget=text_budget):
                self.path = self.root / f"omission-{text_budget}.db"
                self.settings = SqliteSettings(self.path)
                before = len(self.service.calls)
                self.max_event_bytes = 262_144 if text_budget else 2200
                parents: list[dict[str, JsonValue]] = [
                    {**binary_parent(), "id": str(index),
                     "title": f"{index}: " + "x" * (2200 if text_budget else 300),
                     "markets": [quoted_market(question="h" * 900)]}
                    for index in range(2)
                ]
                self.service.text = json.dumps({"title": "P1", "markets": [
                    {"id": 1, "label": "Signal"},
                ]})
                self.server.enqueue(response(parents))
                # When complete selected labels are shortened before either budget admits blocks.
                async with self.scope(self.configure()) as session:
                    await self.poll()
                    request = await self.deliver(session)
                # Then both complete detail blocks are stored and delivered with original quotes.
                expected = "Polymarket · TOP 10" + "".join(
                    f"\n\n{rank:02d} · P1 (https://polymarket.com/event/signal-arrival)"
                    "\nVol：120.5 · Mkts：1/1\n- Signal — 25.50%" for rank in (1, 2)
                )
                calls = self.service.calls[before:]
                self.assertEqual(len(calls), 2)
                self.assertEqual({json.loads(prompt)["title"] for prompt, _, _ in calls}, {
                    f"{index}: " + "x" * (2200 if text_budget else 300) for index in range(2)
                })
                for prompt, _, _ in calls:
                    self.assertEqual(json.loads(prompt)["markets"], [{"id": 1, "label": "h" * 900}])
                signature = sha256(b'["0","1"]').hexdigest()
                self.assert_durable(request, expected,
                                    identity=f"polymarket-top10:v1:1:{signature}")
                self.assertEqual([item.code for item in self.reports.items], ["poll_ok"])
                self.reports.items.clear()
