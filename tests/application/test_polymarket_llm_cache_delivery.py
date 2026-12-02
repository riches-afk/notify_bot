import asyncio
import json
from hashlib import sha256
from unittest.mock import patch

from relay_engine.domain.llm import LlmReply
from tests.application.polymarket_llm_cache_fixture import (
    PolymarketLlmCacheFixture,
    contest_page,
    contest_reply,
    contest_text,
)
from tests.application.polymarket_llm_delivery_data import (
    CHECKPOINT,
    COMPACT_REPLY,
    COMPACT_TEXT,
    IDENTITY,
    PARENT_TITLE,
    SIGNATURE,
    election_page,
)
from tests.sources.polymarket_fixture import response


class PolymarketLlmCacheDeliveryTests(PolymarketLlmCacheFixture):
    async def test_reuses_completed_entries_when_debug_polls_and_sources_overlap(self) -> None:
        # Given ten distinct native title inputs, real TLS acquisition and durable delivery.
        initial = tuple(range(10))
        changed = (9, *range(8), 10)
        replies = {json.dumps({
            "title": f"Which candidate will win scheduled contest {index}?",
            "markets": [{"id": 1, "label": f"Will candidate {index} win the scheduled contest?"}],
        }, separators=(",", ":")): contest_reply(index) for index in range(11)}

        async def complete(
            prompt: str, *, system: str | None = None, node: str | None = None,
        ) -> LlmReply:
            self.service.calls.append((prompt, system, node))
            assert node is not None
            return LlmReply(replies[prompt], node, "stop", True)

        self.debug_enabled = True
        self.enterContext(patch.object(self.service, "complete", complete))
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.reset_case(f"overlap-{streaming}")
                parsed = self.configure_sources(("summary", "summary"))
                observations = ((0, initial, False, 1, 10), (0, changed, True, 2, 11),
                                (0, changed, True, 3, 11), (1, changed, True, 1, 11))
                # When one parent changes, another debug poll repeats, then another source polls.
                async with self.scope(parsed, streaming=streaming) as session:
                    self.assertEqual(self.service.calls, [])
                    for source, indices, fresh, revision, expected_calls in observations:
                        self.server.enqueue(response(contest_page(indices, fresh=fresh)))
                        await asyncio.wait_for(self.scheduler.jobs[source].operation(), 5)
                        request = await self.deliver(session)
                        signature = sha256(json.dumps(
                            [f"contest-{index}" for index in indices], separators=(",", ":"),
                        ).encode()).hexdigest()
                        checkpoint = {"version": 1, "revision": revision,
                                      "last_signature": signature}
                        source_id = "feed" if source == 0 else "feed1"
                        # Then only new input calls the LLM; ranks and local fields stay fresh.
                        self.assertEqual(len(self.service.calls), expected_calls)
                        self.assert_durable(request, contest_text(indices, fresh=fresh),
                                            identity=f"polymarket-top10:v1:{revision}:{signature}")
                        self.assertEqual(await session.repository.get_checkpoint(source_id),
                                         checkpoint)
                    self.assert_counts(4, 4)
                    self.assertEqual([item.code for item in self.reports.items], ["poll_ok"] * 4)

    async def test_calls_again_when_node_or_actual_native_title_input_changes(self) -> None:
        # Given two sources with identical observations but different immutable node selections.
        self.debug_enabled = True
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.reset_case(f"misses-{streaming}")
                self.service.text = COMPACT_REPLY
                parsed = self.configure_sources(("summary", "alternate"))
                requests = []
                # When both sources poll, then the first source receives genuinely changed input.
                async with self.scope(parsed, streaming=streaming) as session:
                    for index in range(2):
                        self.server.enqueue(response(election_page()))
                        await asyncio.wait_for(self.scheduler.jobs[index].operation(), 5)
                        requests.append(await self.deliver(session))
                    self.assertEqual(len(self.service.calls), 2)
                    changed = election_page()
                    changed[0]["title"] = PARENT_TITLE + " Updated"
                    self.service.text = COMPACT_REPLY.replace(
                        "2027 French presidential election winner", "Election results",
                    )
                    self.server.enqueue(response(changed))
                    await self.poll()
                    requests.append(await self.deliver(session))
                    # Then node and input misses retain independent durable identities/checkpoints.
                    self.assertEqual(len(self.service.calls), 3)
                    self.assertEqual([node for _, _, node in self.service.calls],
                                     ["summary", "alternate", "summary"])
                    self.assertNotEqual(self.service.calls[0][0], self.service.calls[2][0])
                    self.assertEqual(await session.repository.get_checkpoint("feed"),
                                     {**CHECKPOINT, "revision": 2})
                    self.assertEqual(await session.repository.get_checkpoint("feed1"), CHECKPOINT)
                for request in requests[:2]:
                    self.assert_durable(request, COMPACT_TEXT, identity=IDENTITY)
                self.assert_durable(requests[2], COMPACT_TEXT.replace(
                    "2027 French presidential election winner", "Election results",
                ), identity=f"polymarket-top10:v1:2:{SIGNATURE}")
                self.assert_counts(3, 3)
