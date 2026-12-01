import pytest

from relay_engine.domain.polymarket_shortening import (
    build_shortening_prompt,
    parse_shortening_reply,
)
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningError
from tests.unit.polymarket_shortening_fixture import parent as observation
from tests.unit.polymarket_shortening_fixture import reply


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


@pytest.mark.parametrize("case", [
    ("short", "C", "longer", "C", False),
    ("abc", "C", "\u754c\u754c", "C", False),
    ("\u754c", "C", "ab", "C", False),
    ("A", "abcdefghij", "Expanded", "abc", True),
    ("A", "abcdefghij", "Expanded", "\u754c\u754c", False),
    ("A", "\u754c\u754c\u754c\u754c", "Expand", "a", False),
    ("A sufficiently long parent title", "C", "Race", "Camille Dupont", True),
])
def test_enforces_combined_budget_when_either_total_metric_grows(
    case: tuple[str, str, str, str, bool],
) -> None:
    # Given field redistribution, equality and independent total byte/codepoint expansion.
    title, label, changed_title, changed_label, accepted = case
    prepared = observation(title, (label,))
    text = reply(prepared, changed_title, (changed_label,))
    # When validating the combined title and market text rather than each individual field.
    if accepted:
        candidate = parse_shortening_reply(prepared, text)
        # Then either field may grow when both combined totals fit.
        assert (candidate.title, candidate.children[0].label) == (changed_title, changed_label)
    else:
        with pytest.raises(SummaryShorteningError) as raised:
            parse_shortening_reply(prepared, text)
        # Then reducing only one total metric cannot bypass the other metric.
        assert raised.value.detail.failure_code == "label_expanded"
        assert raised.value.detail.field == "text"
        assert raised.value.detail.parent_slot == 1


@pytest.mark.parametrize("label", [" leading\t original ", "\u00c9lodie " * 15, "x" * 100])
def test_accepts_unchanged_original_when_it_exceeds_changed_label_rules(label: str) -> None:
    # Given legacy-compatible original labels with whitespace or lengths above soft targets.
    prepared = observation(label, (label,))
    # When no editorial change is proposed.
    candidate = parse_shortening_reply(prepared, reply(prepared))
    # Then unchanged legacy text survives even though it violates changed-label rules.
    assert candidate.title == label
    assert tuple((child.ordinal, child.label) for child in candidate.children) == ((7, label),)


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
    assert tuple(child.label for child in candidate.children) == ("Alex Martin", "alex martin")


def test_allows_meaningful_long_replacements_when_soft_targets_are_exceeded() -> None:
    # Given important deciding context that cannot be compressed to 72/40 codepoints.
    prepared = observation("P" * 100, ("C" * 90,))
    # When replacements shrink without meeting the editorial soft targets.
    candidate = parse_shortening_reply(prepared, reply(prepared, "P" * 80, ("C" * 50,)))
    # Then soft targets do not override a valid combined budget.
    assert candidate.title == "P" * 80
    assert candidate.children[0].label == "C" * 50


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


def test_rejects_invalid_unicode_when_prompt_label_contains_surrogate() -> None:
    # Given corrupted input outside the valid source rendering contract.
    prepared = observation(labels=("private-canary\ud800",))
    # When serializing the integration request.
    with pytest.raises(SummaryShorteningError) as raised:
        build_shortening_prompt(prepared, system_prompt="Test policy")
    # Then serialization failure is contained without preserving unsafe input in the error.
    assert raised.value.detail.stage == "input"
    assert raised.value.__context__ is None
