from dataclasses import replace

import pytest

from relay_engine.domain.polymarket_shortening import (
    build_shortening_prompt,
    parse_shortening_reply,
)
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError
from tests.sources.polymarket_summary_fixture import digest_text
from tests.unit.polymarket_shortening_fixture import observation, reply


@pytest.mark.parametrize("label", [
    " ", " leading", "trailing ", "two  spaces", "a\tb", "a\nb", "a\rb", "a\x00b",
    "a\x7fb", "a\u0085b", "a\u200bb", "a\u202eb", "a\u2028b", "a\u2029b",
    "a\ud800b", "a\udfffb", "a\u00a0b", "a\u2003b",
])
def test_rejects_changed_label_when_whitespace_or_unicode_is_unsafe(label: str) -> None:
    # Given every prohibited control category, surrogate or noncanonical whitespace form.
    prepared = observation()
    text = reply(prepared, labels=(label, "Alex Martin"))
    # When validating a changed title slot without trimming or repairing it.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, text)
    # Then the first invalid child is identified by display slot 1, not original ordinal 7.
    assert raised.value.detail.failure_code == "invalid_label"
    assert raised.value.detail.field == "label"
    assert (raised.value.detail.parent_slot, raised.value.detail.child_slot) == (1, 1)


@pytest.mark.parametrize("original,changed", [
    ("short", "longer"), ("abc", "\u754c\u754c"), ("\u754c", "ab"),
])
def test_rejects_expansion_when_either_codepoints_or_utf8_grows(
    original: str, changed: str,
) -> None:
    # Given independent byte and codepoint expansion cases.
    prepared = observation(original, ())
    # When validating a replacement that grows under either metric.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, reply(prepared, changed))
    # Then neither a shorter codepoint count nor fewer bytes alone is sufficient.
    assert raised.value.detail.failure_code == "label_expanded"
    assert raised.value.detail.field == "title"
    assert raised.value.detail.parent_slot == 1


@pytest.mark.parametrize("label", [" leading\t original ", "\u00c9lodie " * 15, "x" * 100])
def test_accepts_unchanged_original_when_it_exceeds_changed_label_rules(label: str) -> None:
    # Given legacy-compatible original labels with whitespace or lengths above soft targets.
    prepared = observation(label, (label,))
    # When no editorial change is proposed.
    candidate = parse_shortening_reply(prepared, reply(prepared))
    # Then the original contract and exact batch identity are preserved.
    assert candidate is prepared.original_batch


@pytest.mark.parametrize("first,second", [
    ("Dupont", "DUPONT"), ("\u00c9lodie", "E\u0301LODIE"),
    ("Alex Martin", "alex martin"),
])
def test_rejects_collision_when_distinct_siblings_normalize_identically(
    first: str, second: str,
) -> None:
    # Given distinct original children, with NFC and casefold-equivalent candidate labels.
    prepared = observation()
    # When both normalized names lose the original distinction.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, reply(prepared, labels=(first, second)))
    # Then the collision reports the later display slot.
    assert raised.value.detail.failure_code == "label_collision"
    assert (raised.value.detail.parent_slot, raised.value.detail.child_slot) == (1, 2)


def test_rejects_collision_when_unchanged_original_has_noncanonical_whitespace() -> None:
    # Given a legacy original containing repeated whitespace, distinct from its sibling.
    prepared = observation(labels=("Alex  Martin", "Will Alex Martin win?"))
    # When the second label newly collides after whitespace normalization.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, reply(prepared, labels=("Alex  Martin", "alex martin")))
    # Then legacy acceptance does not hide a newly introduced sibling collision.
    assert raised.value.detail.failure_code == "label_collision"


def test_preserves_preexisting_collision_when_originals_already_normalize_equally() -> None:
    # Given preexisting NFC/case/whitespace-equivalent siblings.
    prepared = observation(labels=("Alex  Martin", "ALEX MARTIN"))
    # When a safe compression preserves that preexisting collision.
    candidate = parse_shortening_reply(
        prepared, reply(prepared, labels=("Alex Martin", "alex martin")),
    )
    # Then the feature does not invent stricter identity rules for existing collisions.
    assert "Alex Martin (market-implied probabilities):" in digest_text(candidate)
    assert "alex martin (market-implied probabilities):" in digest_text(candidate)


def test_allows_meaningful_long_replacements_when_soft_targets_are_exceeded() -> None:
    # Given important deciding context that cannot be compressed to 72/40 codepoints.
    prepared = observation("P" * 100, ("C" * 90,))
    # When replacements shrink without meeting the editorial soft targets.
    candidate = parse_shortening_reply(prepared, reply(prepared, "P" * 80, ("C" * 50,)))
    # Then nonexpansion remains the enforced length contract.
    assert "1. " + "P" * 80 in digest_text(candidate)
    assert "C" * 50 + " (market-implied probabilities):" in digest_text(candidate)


def test_rejects_invalid_unicode_when_reply_contains_literal_surrogate() -> None:
    # Given literal invalid UTF-8 Unicode before JSON decoding, rather than a JSON escape.
    prepared = observation()
    # When admitting reply text.
    with pytest.raises(SummaryShorteningError) as raised:
        parse_shortening_reply(prepared, '{"private-canary":"\ud800"}')
    # Then Unicode failure remains typed and contains no unsafe decoder exception.
    assert raised.value.detail.stage == "reply"
    assert raised.value.detail.failure_code == "invalid_label"
    assert raised.value.__context__ is None


def test_rejects_invalid_unicode_when_prompt_context_contains_surrogate() -> None:
    # Given corrupted input outside the valid source rendering contract.
    prepared = observation()
    plan = prepared.render_plan
    assert plan is not None
    child = replace(plan.parents[0].children[0], outcome_label="private-canary\ud800")
    parent = replace(plan.parents[0], children=(child,))
    prepared = replace(prepared, render_plan=replace(plan, parents=(parent,)))
    # When serializing the integration request.
    with pytest.raises(SummaryShorteningError) as raised:
        build_shortening_prompt(prepared)
    # Then serialization failure is contained without preserving unsafe input in the error.
    assert raised.value.detail.stage == "input"
    assert raised.value.__context__ is None
