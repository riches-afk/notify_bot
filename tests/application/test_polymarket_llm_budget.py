import json
from hashlib import sha256

from relay_engine.domain.llm import LlmError
from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_fixture import response
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


class PolymarketLlmBudgetTests(PolymarketLlmDeliveryFixture):
    async def test_delivers_shortened_titles_when_original_base_exceeds_either_cap(self) -> None:
        # Given original cores above plaintext, caller JSON, or global model JSON limits.
        for limit in ("text", "event", "model"):
            for streaming in (False, True):
                with self.subTest(limit=limit, streaming=streaming):
                    self.path = self.root / f"rescue-{limit}-{streaming}.db"
                    self.settings = SqliteSettings(self.path)
                    self.max_event_bytes = 2200 if limit == "event" else MAX_EVENT_BYTES
                    self.event_budget_bytes = 20000 if limit == "model" else 500
                    count = 10 if limit == "model" else 2
                    title = "\u754c" * 5000 if limit == "model" else "x" * (
                        3000 if limit == "text" else 900
                    )
                    parents: list[dict[str, JsonValue]] = [
                        {**binary_parent(), "id": str(index), "title": f"{index}: {title}"}
                        for index in range(count)
                    ]
                    self.service.text = json.dumps({"title": "P", "markets": [
                        {"id": 1, "label": "Signal"},
                    ]})
                    before = len(self.service.calls)
                    self.server.enqueue(response(parents))
                    # When the public native poll shortens all candidates before creating an event.
                    async with self.scope(self.configure(), streaming=streaming) as session:
                        await self.poll()
                        request = await self.deliver(session)
                        checkpoint = await session.repository.get_checkpoint("feed")
                    # Then complete details reach SQLite despite the oversized original cores.
                    expected = "Polymarket \u00b7 TOP 10" + "".join(
                        f"\n\n{rank:02d} \u00b7 P (https://polymarket.com/event/signal-arrival)"
                        "\nVol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n- Signal \u2014 25.50%"
                        for rank in range(1, count + 1)
                    )
                    signature = sha256(json.dumps(
                        [str(index) for index in range(count)], separators=(",", ":"),
                    ).encode()).hexdigest()
                    self.assert_durable(request, expected,
                                        identity=f"polymarket-top10:v1:1:{signature}")
                    self.assertEqual(checkpoint, {
                        "version": 1, "last_signature": signature, "revision": 1,
                    })
                    calls = self.service.calls[before:]
                    self.assertEqual(len(calls), count)
                    self.assertEqual({json.loads(prompt)["title"] for prompt, _, _ in calls},
                                     {f"{index}: {title}" for index in range(count)})
                    for prompt, _, _ in calls:
                        self.assertEqual(json.loads(prompt)["markets"], [
                            {"id": 1, "label": "Will the signal arrive?"},
                        ])
                    self.assert_counts(1, 1)

    async def test_commits_nothing_when_final_parent_fallback_keeps_base_oversized(self) -> None:
        # Given original cores that cannot fit after unchanged, invalid or failed parent work.
        for failure in ("unchanged", "invalid", "provider"):
            with self.subTest(failure=failure):
                self.path = self.root / f"oversized-{failure}.db"
                self.settings = SqliteSettings(self.path)
                parents: list[dict[str, JsonValue]] = [
                    {**binary_parent(), "id": str(index), "title": f"{index}: " + "x" * 3000}
                    for index in range(2)
                ]
                self.service.error = LlmError("provider_error") if failure == "provider" else None
                self.service.texts = [json.dumps({
                    "title": parent["title"] if failure == "unchanged" else "Short",
                    "markets": ([{"id": 1, "label": "Will the signal arrive?"}]
                                if failure == "unchanged" else []),
                }) for parent in parents]
                before = len(self.service.calls)
                self.server.enqueue(response(parents))
                # When the public poll finishes all parent outcomes and the final base still fails.
                async with self.scope(self.configure()) as session:
                    await self.poll()
                    checkpoint = await session.repository.get_checkpoint("feed")
                # Then inference was attempted, but no event, delivery or checkpoint was committed.
                self.assertEqual(len(self.service.calls), before + 2)
                self.assertIsNone(checkpoint)
                self.assert_counts(0, 0)

    async def test_uses_dynamic_budget_when_llm_summary_is_disabled(self) -> None:
        # Given the same complete original block under two configured shared pools.
        self.summary_enabled = False
        title, question = "x" * 1800, "q" * 600
        for contribution in (200, 800):
            with self.subTest(contribution=contribution):
                self.path = self.root / f"disabled-{contribution}.db"
                self.settings = SqliteSettings(self.path)
                self.event_budget_bytes = contribution
                self.server.enqueue(response([{
                    **binary_parent(), "id": "disabled", "title": title,
                    "markets": [quoted_market(question=question)],
                }]))
                # When the native poll bypasses LLM work and allocates original labels.
                async with self.scope(self.configure()) as session:
                    await self.poll()
                    request = await self.deliver(session)
                # Then only the pool admitting the whole block includes its original details.
                expected = (f"Polymarket \u00b7 TOP 10\n\n01 \u00b7 {title} "
                            "(https://polymarket.com/event/signal-arrival)")
                if contribution == 800:
                    expected += f"\nVol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n- {question} \u2014 25.50%"
                signature = sha256(b'["disabled"]').hexdigest()
                self.assert_durable(request, expected,
                                    identity=f"polymarket-top10:v1:1:{signature}")
                self.assertEqual(self.service.calls, [])
                self.assertLessEqual(len(expected.encode("utf-8")), contribution * 10)
                self.assert_counts(1, 1)
