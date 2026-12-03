from dataclasses import FrozenInstanceError, replace
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue, SourceBatch, SourceEvent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import (
    PolymarketCheckpoint,
    PolymarketSettings,
    observation_batch,
    prepare_observation,
)
from relay_engine.domain.polymarket_rendering import (
    ChildTitleReplacement,
    ParentTitleReplacement,
    PreparedObservation,
    render_replacements,
)
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import PreparedPage
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_mixed_fixture import MIXED_NOW, MIXED_TEXT, mixed_page
from tests.sources.polymarket_summary_fixture import binary_parent, digest_text, quoted_market


def shortened(observation: PreparedObservation) -> SourceBatch:
    plan = observation.render_plan
    assert plan is not None
    return render_replacements(observation, tuple(
        ParentTitleReplacement(parent.ordinal, f"P{parent.ordinal}", tuple(
            ChildTitleReplacement(child.ordinal, f"C{child.ordinal}")
            for child in parent.children
        )) for parent in plan.parents
    ))


class PolymarketRenderPlanTests(TestCase):
    def test_keeps_slots_and_fragments_when_all_summary_kinds_are_shortened(self) -> None:
        # Given all five kinds, recovered children and parents with no visible details.
        page = prepare_page([*mixed_page()], now=MIXED_NOW)
        observation = prepare_observation(page, None, MAX_EVENT_BYTES)
        plan = observation.render_plan
        assert plan is not None
        self.assertEqual(digest_text(observation.original_batch), MIXED_TEXT)
        self.assertEqual([parent.kind for parent in plan.parents[:5]], [
            "binary", "categorical", "date_ladder", "numeric_ladder", "unknown",
        ])
        self.assertEqual([[child.ordinal for child in parent.children] for parent in plan.parents],
                         [[1], [2, 3, 1], [6, 3, 5], [6, 7, 1], [3, 4, 5], [3], [], [], [], []])
        expected = MIXED_TEXT
        for parent in plan.parents:
            expected = expected.replace(f"{parent.ordinal:02d} · {parent.title}",
                                        f"{parent.ordinal:02d} · P{parent.ordinal}")
            for child in parent.children:
                expected = expected.replace(f"- {child.label} —", f"- C{child.ordinal} —")
        # When only recorded title slots are replaced.
        candidate = shortened(observation)
        # Then every non-title character and the original batch remain intact.
        self.assertEqual(digest_text(candidate), expected)
        self.assertEqual(digest_text(observation.original_batch), MIXED_TEXT)
        self.assertEqual(observation.original_batch,
                         observation_batch(page, None, MAX_EVENT_BYTES))

    def test_freezes_whole_block_omission_when_titles_shrink_under_either_budget(self) -> None:
        # Given blocks omitted by either plaintext reservation or the serialized-event cap.
        for mode in ("text", "event"):
            title = "x" * (2200 if mode == "text" else 300)
            parents: list[JsonValue] = [
                {**binary_parent(), "id": str(index), "title": title,
                 "markets": [quoted_market(question="h" * (900 if mode == "text" else 80))]}
                for index in range(2)
            ]
            page = prepare_page(parents, now=MIXED_NOW)
            base_page = prepare_page([{**binary_parent(), "id": str(index), "title": title,
                                      "markets": []} for index in range(2)],
                                     now=MIXED_NOW)
            base = observation_batch(base_page, None, MAX_EVENT_BYTES)
            cap = (MAX_EVENT_BYTES if mode == "text"
                   else len(base.events[0].model_dump_json().encode("utf-8")))
            observation = prepare_observation(page, None, cap)
            plan = observation.render_plan
            assert plan is not None
            # When shortening would otherwise free space for the omitted details.
            candidate = shortened(observation)
            # Then the original admission decision remains frozen, not recomputed.
            with self.subTest(budget=mode):
                self.assertEqual([parent.children for parent in plan.parents], [(), ()])
                self.assertEqual(digest_text(candidate),
                                 "Polymarket · TOP 10\n\n01 · P1 "
                                 "(https://polymarket.com/event/signal-arrival)\n\n02 · P2 "
                                 "(https://polymarket.com/event/signal-arrival)")
                short_page = replace(page, parents=tuple(replace(parent, title="P")
                                                        for parent in page.parents))
                fresh = prepare_observation(short_page, None, cap)
                assert fresh.render_plan is not None
                self.assertTrue(fresh.render_plan.parents[0].children)

    def test_preserves_all_metadata_when_building_separate_candidate(self) -> None:
        # Given an original event carrying timestamp, attributes and a durable checkpoint.
        observation = prepare_observation(prepare_page([binary_parent()], now=MIXED_NOW),
                                          None, MAX_EVENT_BYTES, tag_filter_enabled=True)
        original = observation.original_batch
        event_with_metadata = SourceEvent(
            external_id=original.events[0].external_id, occurred_at=MIXED_NOW,
            content=original.events[0].content, attributes={"nested": ["unchanged", 7]},
        )
        observation = replace(observation, original_batch=SourceBatch(
            events=(event_with_metadata,), has_checkpoint=original.has_checkpoint,
            checkpoint=original.checkpoint,
        ))
        # When rendering a separate candidate.
        candidate = shortened(observation)
        # Then all event and batch metadata survive exactly.
        self.assertEqual(candidate.events[0].model_dump(exclude={"content"}),
                         event_with_metadata.model_dump(exclude={"content"}))
        self.assertEqual((candidate.has_checkpoint, candidate.checkpoint),
                         (original.has_checkpoint, original.checkpoint))
        self.assertTrue(digest_text(candidate).startswith(
            "Polymarket · TOP 10\n\n01 · P1 (https://polymarket.com/event/signal-arrival)\n",
        ))

    def test_returns_exact_original_when_every_replacement_is_unchanged(self) -> None:
        # Given already-rendered visible titles.
        observation = prepare_observation(prepare_page([binary_parent()], now=MIXED_NOW),
                                          None, MAX_EVENT_BYTES)
        plan = observation.render_plan
        assert plan is not None
        titles = tuple(ParentTitleReplacement(parent.ordinal, parent.title, tuple(
            ChildTitleReplacement(child.ordinal, child.label) for child in parent.children
        )) for parent in plan.parents)
        # When no title changes.
        candidate = render_replacements(observation, titles)
        # Then identity is retained for the no-change path.
        self.assertIs(candidate, observation.original_batch)

    def test_skips_plan_when_same_ids_suppress_even_unrenderable_titles(self) -> None:
        # Given a durable baseline and now-oversized text under the same ordered IDs.
        page = prepare_page([event("same")], now=MIXED_NOW)
        original = observation_batch(page, None, MAX_EVENT_BYTES)
        baseline = PolymarketCheckpoint.model_validate(original.checkpoint)
        page = replace(page, parents=(replace(page.parents[0], title="x" * 7000),))
        # When normal suppression precedes any rendering or plan construction.
        observation = prepare_observation(page, baseline, 1)
        # Then no event or checkpoint is emitted and no plan exists.
        self.assertEqual(observation.original_batch, SourceBatch(events=()))
        self.assertIsNone(observation.render_plan)

    def test_retains_empty_digest_and_revisions_when_debug_or_tags_are_enabled(self) -> None:
        # Given empty observations and both header policies.
        for tags in (False, True):
            first = prepare_observation(PreparedPage((), ()), None, MAX_EVENT_BYTES,
                                        tag_filter_enabled=tags)
            baseline = PolymarketCheckpoint.model_validate(first.original_batch.checkpoint)
            # When debug emits the same empty observation again.
            debug = prepare_observation(PreparedPage((), ()), baseline, MAX_EVENT_BYTES,
                                        debug=True, tag_filter_enabled=tags)
            # Then empty observations never create title work but keep v1 revision semantics.
            self.assertIsNone(first.render_plan)
            self.assertIsNone(debug.render_plan)
            self.assertEqual(digest_text(debug.original_batch), digest_text(first.original_batch))
            self.assertTrue(digest_text(debug.original_batch).endswith(
                "No matching active events available." if tags else "No active events available.",
            ))
            checkpoint = PolymarketCheckpoint.model_validate(debug.original_batch.checkpoint)
            self.assertEqual(checkpoint.revision, 2)
            self.assertEqual(debug.original_batch.events[0].external_id,
                             f"polymarket-top10:v1:2:{baseline.last_signature}")

    def test_rechecks_actual_caps_when_replacement_serialization_expands(self) -> None:
        # Given exact text and serialized-event boundaries, including JSON escaping.
        budget = PolymarketSettings().total_text_budget
        for mode in ("text", "event"):
            header = "Polymarket · TOP 10\n\n01 · "
            link = " (https://polymarket.com/event/event-limit)"
            title = "x" * (budget - len((header + link).encode()) if mode == "text" else 100)
            page = prepare_page([event("limit", title)], now=MIXED_NOW)
            original = observation_batch(page, None, MAX_EVENT_BYTES)
            cap = (MAX_EVENT_BYTES if mode == "text"
                   else len(original.events[0].model_dump_json().encode("utf-8")))
            observation = prepare_observation(page, None, cap)
            label = title + "x" if mode == "text" else '"' * len(title)
            # When a candidate exceeds plaintext by one byte or serialized JSON through escaping.
            with self.subTest(budget=mode), self.assertRaises(SourceError) as raised:
                render_replacements(observation, (ParentTitleReplacement(1, label, ()),))
            # Then no oversized candidate is returned or original input changed.
            self.assertEqual(raised.exception.code, "limit")
            self.assertEqual(observation.original_batch, original)

    def test_hides_text_and_freezes_slots_when_observation_is_inspected(self) -> None:
        # Given title-bearing values and quote context with a private canary.
        page = prepare_page([{**binary_parent(), "title": "private-title-canary"}], now=MIXED_NOW)
        observation = prepare_observation(page, None, MAX_EVENT_BYTES)
        plan = observation.render_plan
        assert plan is not None
        # When automatic representations are inspected or slots are assigned.
        representations = repr((observation, plan, plan.parents, plan.parents[0].children))
        for target, attribute in (
            (observation, "original_batch"), (plan, "parents"),
            (plan.parents[0], "title"), (plan.parents[0].children[0], "label"),
        ):
            with self.assertRaises(FrozenInstanceError):
                setattr(target, attribute, None)
        # Then neither source text nor quote labels leak and the frozen value is unchanged.
        self.assertNotIn("private-title-canary", representations)
        self.assertNotIn("Will the signal arrive?", representations)
        self.assertNotIn("Yes", representations)

    def test_exposes_no_children_when_parent_details_cannot_be_parsed(self) -> None:
        # Given a title-only parent beside a parent with malformed optional details.
        page = prepare_page([event("title-only"), {**binary_parent(), "markets": {}}],
                            now=MIXED_NOW)
        # When preparing title work from the actual parsed page.
        observation = prepare_observation(page, None, MAX_EVENT_BYTES)
        # Then both parents retain original slots without invented child input.
        plan = observation.render_plan
        assert plan is not None
        self.assertEqual([(parent.ordinal, parent.children) for parent in plan.parents],
                         [(1, ()), (2, ())])
        self.assertIsNone(plan.parents[1].kind)


class PolymarketObservationSourceTests(IsolatedAsyncioTestCase):
    async def test_exposes_original_and_slots_when_fetching_observation(self) -> None:
        """Given one parent; When acquired structurally; Then ordinary fetch remains identical."""
        with https_server() as server:
            server.enqueue(response([binary_parent()]))
            server.enqueue(response([binary_parent()]))
            async with polymarket_source(server) as source:
                observation = await source.fetch_observation(None)
                ordinary = await source.fetch(None)
        self.assertEqual(observation.original_batch, ordinary)
        self.assertEqual(digest_text(observation.original_batch), digest_text(ordinary))
        self.assertIsNotNone(observation.render_plan)
        self.assertEqual(server.records.qsize(), 2)
