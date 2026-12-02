from hashlib import sha256

from relay_engine.domain.llm import LlmError
from tests.application.polymarket_llm_cache_fixture import PolymarketLlmCacheFixture
from tests.application.polymarket_llm_delivery_data import (
    CHECKPOINT,
    COMPACT_TEXT,
    IDENTITY,
    ORIGINAL_TEXT,
    PARENT_TITLE,
    SIGNATURE,
    election_page,
)
from tests.sources.polymarket_fixture import response


class PolymarketLlmCacheProgressTests(PolymarketLlmCacheFixture):
    async def test_retains_suppression_and_empty_progress_when_native_cache_is_warm(self) -> None:
        # Given a committed non-debug baseline with a validated native cache entry.
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.reset_case(f"progress-{streaming}")
                async with self.scope(self.configure(), streaming=streaming) as session:
                    self.server.enqueue(response(election_page()))
                    await self.poll()
                    first = await self.deliver(session)
                    suppressed = election_page()
                    suppressed[0]["title"] = PARENT_TITLE + " Updated"
                    # When unchanged IDs, repeated empty pages and returning cached input arrive.
                    self.server.enqueue(response(suppressed))
                    await self.poll()
                    self.assertEqual(await session._router.run_once(), 0)
                    self.assertEqual(await session.repository.get_checkpoint("feed"), CHECKPOINT)
                    self.server.enqueue(response([]))
                    await self.poll()
                    empty = await self.deliver(session)
                    empty_signature = sha256(b"[]").hexdigest()
                    self.assertEqual(await session.repository.get_checkpoint("feed"), {
                        "version": 1, "revision": 2, "last_signature": empty_signature,
                    })
                    self.server.enqueue(response([]))
                    await self.poll()
                    self.assertEqual(await session._router.run_once(), 0)
                    returning = election_page()
                    returning[0]["slug"] = "returning-election"
                    self.server.enqueue(response(returning))
                    await self.poll()
                    final = await self.deliver(session)
                    # Then suppressed and empty work skip inference; returning links stay current.
                    self.assertEqual(len(self.service.calls), 1)
                    self.assertEqual(await session.repository.get_checkpoint("feed"),
                                     {**CHECKPOINT, "revision": 3})
                    self.assertEqual(await session._dispatcher.run_once(), 0)
                self.assert_durable(first, COMPACT_TEXT, identity=IDENTITY)
                self.assert_durable(
                    empty, "Polymarket \u00b7 TOP 10\n\nNo active events available.",
                    identity=f"polymarket-top10:v1:2:{empty_signature}",
                )
                self.assert_durable(final, COMPACT_TEXT.replace(
                    "/event/election-winner", "/event/returning-election",
                ), identity=f"polymarket-top10:v1:3:{SIGNATURE}")
                self.assert_counts(3, 3)
                self.assertEqual([item.code for item in self.reports.items], ["poll_ok"] * 5)

    async def test_retries_failed_input_when_later_native_observation_is_eligible(self) -> None:
        # Given a recoverable LLM failure durably committed as the original digest.
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.reset_case(f"retry-{streaming}")
                self.service.error = LlmError("rate_limited", status_code=429)
                requests = []
                # When later ordered IDs make the same failed input eligible, then repeat success.
                async with self.scope(self.configure(), streaming=streaming) as session:
                    for identifier in ("election", "retry", "reused"):
                        self.server.enqueue(response(election_page(identifier)))
                        await self.poll()
                        requests.append(await self.deliver(session))
                        self.service.error = None
                    # Then failure retries once, success is reused and every checkpoint advances.
                    signature = sha256(b'["reused"]').hexdigest()
                    self.assertEqual(await session.repository.get_checkpoint("feed"), {
                        "version": 1, "revision": 3, "last_signature": signature,
                    })
                    self.assertEqual(len(self.service.calls), 2)
                for revision, identifier, request, text in zip(
                    (1, 2, 3), ("election", "retry", "reused"), requests,
                    (ORIGINAL_TEXT, COMPACT_TEXT, COMPACT_TEXT), strict=True,
                ):
                    signature = sha256(f'["{identifier}"]'.encode()).hexdigest()
                    self.assert_durable(request, text,
                                        identity=f"polymarket-top10:v1:{revision}:{signature}")
                self.assert_counts(3, 3)
                self.assertEqual([item.code for item in self.reports.items], [
                    "summary_shortening_fallback", "poll_ok", "poll_ok", "poll_ok",
                ])
