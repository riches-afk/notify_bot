import json
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError
from relay_engine.domain.models import MAX_EVENT_BYTES, TextContent, TextPresentation, TextSpan
from relay_engine.domain.polymarket import PolymarketSettings, prepare_observation
from relay_engine.domain.polymarket_rendering import ChildTitleSlot, ParentTitleSlot
from relay_engine.domain.polymarket_summary import prepare_page
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_SECOND,
    ORIGINAL_THIRD,
    PARENTS,
    REPLIES,
    REQUESTS,
    SHORT_BLOCKS,
    RecordingService,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply
from tests.sources.polymarket_fixture import event
from tests.sources.polymarket_mixed_fixture import MIXED_NOW


class PolymarketPerEventTests(IsolatedAsyncioTestCase):
    async def test_retains_all_ranks_when_one_hundred_prepared_parents_shorten(self) -> None:
        # Given a real prepared 100-parent observation admitted under the existing byte caps.
        page = prepare_page([
            event(str(i), f"Row {i}") | {"slug": str(i), "volume24hr": None}
            for i in range(1, 101)
        ], now=MIXED_NOW, top_n=100)
        prepared = prepare_observation(page, None, MAX_EVENT_BYTES, top_n=100,
                                       max_text_bytes=PolymarketSettings(top_n=100).total_text_budget)
        original = prepared.original_batch.model_dump_json()
        service = RecordingService(tuple(
            reply(json.dumps({"title": f"P{i}", "markets": []})) for i in range(1, 101)
        ))
        reports = Reports()
        # When every parent receives its own successful title-only replacement.
        result = await shorten_observation(
            prepared, service, node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, system_prompt="test instruction",
        )
        # Then one event keeps all 100 ordered rows and its original checkpoint and metadata.
        only_event, = result.events
        self.assertEqual(only_event.content, TextContent(
            text="\n\n".join((
                "Polymarket · TOP 100",
                *(f"{i:02d} · P{i} (https://polymarket.com/event/{i})\nMkts：0/0"
                  for i in range(1, 101)),
            )),
            presentation=TextPresentation(spans=(
                TextSpan(text="Polymarket · TOP 100", bold=True),
                *(span for i in range(1, 101) for span in (
                    TextSpan(text=f"\n\n{i:02d} · "),
                    TextSpan(text=f"P{i}", bold=True, url=f"https://polymarket.com/event/{i}"),
                    TextSpan(text="\nMkts：0/0"),
                )),
            )),
        ))
        self.assertEqual(result, prepared.original_batch.model_copy(update={
            "events": (prepared.original_batch.events[0].model_copy(update={
                "content": only_event.content,
            }),),
        }))
        self.assertEqual(prepared.original_batch.model_dump_json(), original)
        self.assertEqual([json.loads(prompt) for prompt, _, _ in service.calls], [
            {"title": f"Row {i}", "markets": []} for i in range(1, 101)
        ])
        self.assertEqual(reports.items, [])

    async def test_preserves_one_durable_digest_when_all_parents_shorten_independently(
        self,
    ) -> None:
        # Given three parents, including a title-only parent and nonconsecutive child ordinals.
        prepared = observation()
        original = prepared.original_batch.model_dump_json()
        service = RecordingService(tuple(reply(text) for text in REPLIES))
        # When each parent receives an independent completion.
        result = await shorten_observation(
            prepared, service, node="summary", timeout_seconds=1,
            source_id="feed", reporter=Reports(), system_prompt="test instruction",
        )
        # Then one durable event retains local quotes, details, metadata and checkpoint.
        assert_expected_batch(result, "\n\n".join((HEADER, *SHORT_BLOCKS)))
        self.assertEqual(prepared.original_batch.model_dump_json(), original)
        self.assertEqual(
            [json.dumps(json.loads(prompt), sort_keys=True) for prompt, _, _ in service.calls],
            [json.dumps(json.loads(expected), sort_keys=True) for expected in REQUESTS],
        )
        self.assertEqual(
            [(system, node) for _, system, node in service.calls],
            [("test instruction", "summary")] * 3,
        )

    async def test_preserves_sibling_successes_when_middle_parent_has_expected_failure(
        self,
    ) -> None:
        # Given success/failure/success, with distinct provider, reply and schema failures.
        failures = (
            LlmError("provider_error", status_code=503),
            reply("{invalid-json"),
            reply(REPLIES[1], complete=False),
            reply('{"title":"2032 host city","markets":[{"id":1,"label":"Invented"}]}'),
        )
        for failure in failures:
            with self.subTest(failure=failure):
                prepared = observation()
                service = RecordingService((reply(REPLIES[0]), failure, reply(REPLIES[2])))
                # When the middle parent cannot supply an admissible replacement.
                result = await shorten_observation(
                    prepared, service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=Reports(), system_prompt="test instruction",
                )
                # Then only that parent falls back, and the later parent still succeeds.
                assert_expected_batch(result, "\n\n".join((
                    HEADER, SHORT_BLOCKS[0], ORIGINAL_SECOND, SHORT_BLOCKS[2],
                )))
                self.assertEqual(len(service.calls), 3)

    async def test_rejects_parent_patch_when_market_ids_are_not_exact_ordered_integers(
        self,
    ) -> None:
        # Given missing, extra, duplicate, foreign, reordered and coercible IDs for parent 3.
        invalid_markets = (
            '[]',
            '[{"id":1,"label":"North City"}]',
            '[{"id":1,"label":"North City"},{"id":11,"label":"South Town"},'
            '{"id":19,"label":"East City"}]',
            '[{"id":1,"label":"North City"},{"id":1,"label":"South Town"}]',
            '[{"id":7,"label":"North City"},{"id":11,"label":"South Town"}]',
            '[{"id":11,"label":"South Town"},{"id":1,"label":"North City"}]',
            '[{"id":"1","label":"North City"},{"id":11,"label":"South Town"}]',
            '[{"id":1.0,"label":"North City"},{"id":11,"label":"South Town"}]',
            '[{"id":true,"label":"North City"},{"id":11,"label":"South Town"}]',
        )
        for markets in invalid_markets:
            with self.subTest(markets=markets):
                service = RecordingService((
                    reply(REPLIES[0]), reply(REPLIES[1]),
                    reply('{"title":"2028 championship winner","markets":' + markets + '}'),
                ))
                # When the IDs differ from the frozen [1, 11] sequence or integer types.
                result = await shorten_observation(
                    observation(), service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=Reports(), system_prompt="test instruction",
                )
                # Then correspondence failure cannot alter child mapping or successful siblings.
                assert_expected_batch(result, "\n\n".join((
                    HEADER, SHORT_BLOCKS[0], SHORT_BLOCKS[1], ORIGINAL_THIRD,
                )))

    async def test_uses_parent_combined_budget_when_title_and_market_lengths_trade_space(
        self,
    ) -> None:
        # Given equal/shrinking totals, independent metric growth and a growing child label.
        cases = (
            ("A", "abcdefghij", "Expanded", "abc", True),
            ("A", "abcdefghij", "Expanded", "ab", True),
            ("A", "abcdefghij", "Expanded", "\u754c\u754c", False),
            ("A", "\u754c\u754c\u754c\u754c", "Expand", "a", False),
            ("A parent title with ample space", "X", "Race", "Camille Dupont", True),
        )
        for title, label, changed_title, changed_label, accepted in cases:
            with self.subTest(title=title, label=label, changed_label=changed_label):
                parent = ParentTitleSlot(
                    1, title, "unknown",
                    children=(ChildTitleSlot(7, label, "Yes", "60.00%", False),),
                )
                prepared = observation((parent, *PARENTS[1:]))
                first_reply = json.dumps({
                    "title": changed_title, "markets": [{"id": 7, "label": changed_label}],
                })
                service = RecordingService((
                    reply(first_reply), reply(REPLIES[1]), reply(REPLIES[2]),
                ))
                expected_title, expected_label = (
                    (changed_title, changed_label) if accepted else (title, label)
                )
                first_block = (
                    f"01 · {expected_title}\n- {expected_label} — 60.00%"
                )
                # When redistribution must fit both codepoints and UTF-8 bytes within this parent.
                result = await shorten_observation(
                    prepared, service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=Reports(), system_prompt="test instruction",
                )
                # Then title growth can use child savings, but cannot borrow sibling savings.
                assert_expected_batch(result, "\n\n".join((
                    HEADER, first_block, SHORT_BLOCKS[1], SHORT_BLOCKS[2],
                )))

    async def test_rejects_parent_patch_when_changed_text_is_unsafe_or_collides(self) -> None:
        # Given unsafe title/child text and newly casefold- or NFC-equivalent child labels.
        cases = (
            ("Bad\nTitle", "North City", "South Town"),
            ("Bad\u202eTitle", "North City", "South Town"),
            ("Winner", "North\x00City", "South Town"),
            ("Winner", "North  City", "South Town"),
            ("Winner", "North\u00a0City", "South Town"),
            ("Winner", "North\ud800City", "South Town"),
            ("Winner", "North City", "NORTH CITY"),
            ("Winner", "\u00c9lodie", "E\u0301LODIE"),
        )
        for title, first, second in cases:
            with self.subTest(title=title, first=first, second=second):
                invalid_reply = json.dumps({"title": title, "markets": [
                    {"id": 1, "label": first}, {"id": 11, "label": second},
                ]})
                service = RecordingService((
                    reply(REPLIES[0]), reply(REPLIES[1]), reply(invalid_reply),
                ))
                # When valid IDs accompany unsafe text despite ample combined length savings.
                result = await shorten_observation(
                    observation(), service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=Reports(), system_prompt="test instruction",
                )
                # Then reject the whole affected parent without losing its siblings' changes.
                assert_expected_batch(result, "\n\n".join((
                    HEADER, SHORT_BLOCKS[0], SHORT_BLOCKS[1], ORIGINAL_THIRD,
                )))
