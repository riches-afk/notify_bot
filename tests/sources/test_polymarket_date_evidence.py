from datetime import UTC, datetime
from decimal import Decimal

import pytest

from relay_engine.domain.models import JsonValue
from tests.sources.polymarket_date_fixture import children, date_parent, date_summary
from tests.sources.polymarket_summary_fixture import WireObject


@pytest.mark.parametrize("deadline", [
    "2027-01-01", "January 1", "1 January", "tomorrow", "next year", "01/02/2027 UTC",
    "2027-02-29 UTC", "2027-02-30 UTC", "0000-01-01 UTC", "2027-13-01 UTC",
    "2027-01-01 ET", "January 1, 2027 EST", "2027-01-01T00:00", "2027-01-01 00:00Z",
    "2027-01-01T24:00Z", "2027-01-01T00:00+24:00", "2027-01-01T00:00+01:99",
    "2027-01-01T00:00:00.1234567Z", "2027-01-01T00:00:60Z", "Jan. 1, 2027 UTC",
    "2027-W01-1 UTC", "20270101 UTC", "2027-01-01 UTC extra",
])
def test_uses_unknown_when_absolute_deadline_has_unsupported_or_invalid_semantics(
    deadline: str,
) -> None:
    # Given one unsupported original node, even though endDate/title could suggest a repair.
    parent = {**date_parent((deadline, "2028-01-01 UTC")), "title": "Deadlines 2027 UTC",
              "endDate": "2027-01-01T00:00Z"}
    # When the actual classifier sees all original children.
    summary = date_summary(parent)
    # Then semantic uncertainty is ordinary unknown, retaining useful actual quotes.
    assert (summary.kind, [m.id for m in summary.markets]) == ("unknown", ["date-2", "date-1"])
    assert [m.quote.price for m in summary.markets] == [Decimal("0.2"), Decimal("0.1")]


@pytest.mark.parametrize("location", ["parent", "children"])
@pytest.mark.parametrize("sentence", ["All deadlines are UTC.",
                                       "Published rules apply. All deadlines are UTC. More rules."])
def test_accepts_date_only_when_exact_standalone_utc_sentence_corroborates(
    location: str, sentence: str,
) -> None:
    # Given bare dates with explicit common-child or parent timezone corroboration.
    parent = date_parent(("2027-01-01", "2 Jan 2027"))
    targets = [parent] if location == "parent" else children(parent)
    for target in targets:
        target["description"] = sentence
    # When prepared.
    summary = date_summary(parent)
    # Then the dates form one scale without borrowing a year or title.
    assert (summary.kind, [m.id for m in summary.markets]) == ("date_ladder", ["date-1", "date-2"])


@pytest.mark.parametrize("sentence", [
    "all deadlines are UTC.", "All deadlines are UTC", "Not All deadlines are UTC.",
    "The phrase All deadlines are UTC. is quoted.", "All deadlines are UTC.extra",
])
def test_uses_unknown_when_utc_sentence_is_inexact_or_embedded(sentence: str) -> None:
    # Given unzoned dates and text that does not provide the exact standalone sentence.
    parent = {**date_parent(("2027-01-01", "2027-01-02")), "description": sentence}
    # When prepared.
    summary = date_summary(parent)
    # Then corroboration cannot be guessed from substrings.
    assert summary.kind == "unknown"


@pytest.mark.parametrize("conflict", [
    "All deadlines are ET.", "All deadlines are EST.", "All deadlines are UTC+01:00.",
    "The deadline is 2027-01-01 ET.", "Deadline timezone: America/New_York.",
    "Deadline: 2027-01-01T00:00-05:00.",
    "All deadlines are UTC+5.", "Timezone: ET.",
    "Deadline: January 1, 2027 EST.", "Deadlines resolve at 11:59 PM ET.",
])
@pytest.mark.parametrize("location", ["parent", "child", "label"])
def test_rejects_date_only_when_any_other_field_explicitly_conflicts_with_utc(
    conflict: str, location: str,
) -> None:
    # Given trailing UTC and corroboration, plus independent conflicting deadline evidence.
    parent = {**date_parent(), "description": "All deadlines are UTC."}
    markets = children(parent)
    if location == "parent":
        parent["description"] = f"All deadlines are UTC. {conflict}"
    else:
        field = "groupItemTitle" if location == "label" else "description"
        for child in markets:
            child[field] = conflict
    # When every evidence field is checked before description consistency and selection.
    summary = date_summary(parent)
    # Then a separate UTC field cannot override an explicit non-UTC declaration.
    assert summary.kind == "unknown"


@pytest.mark.parametrize(("left", "right"), [
    (None, None), ("Common rules.", "Common rules."),
    ("Resolve by 2026-12-31 UTC.", "Resolve by 2027-01-01 UTC."),
    ("Observe 2026-12-31 UTC and 2027-01-01 UTC.",
     "Observe 2026-12-31 UTC and 2027-01-01 UTC."),
])
def test_recognizes_family_when_only_one_verified_description_span_varies(
    left: str | None, right: str | None,
) -> None:
    # Given absent, common or exactly deadline-substituted child descriptions.
    parent = date_parent()
    for child, description in zip(children(parent), (left, right), strict=True):
        child["description"] = description
    # When prepared.
    summary = date_summary(parent)
    # Then verified description consistency preserves the date interpretation.
    assert summary.kind == "date_ladder"


@pytest.mark.parametrize(("description", "kind", "selected"), [
    ("Observe 2026-12-31 UTC and 2027-01-01 UTC.", "date_ladder", []),
    ("2026-12-31 UTC 2026-12-31 UTC 2027-01-01 UTC 2027-01-01 UTC.",
     "unknown", ["date-2", "date-1"]),
])
def test_preserves_expiry_when_identical_common_rules_mention_original_deadlines(
    description: str, kind: str, selected: list[str],
) -> None:
    # Given common rules and original deadlines that have both expired.
    parent = date_parent()
    for child in children(parent):
        child["description"] = description
    # When classification runs after both dates, retaining the repeated-span refusal rule.
    summary = date_summary(parent, now=datetime(2030, 1, 1, tzinfo=UTC))
    # Then valid common rules cannot revive expired quotes via unknown fallback.
    assert (summary.kind, summary.total_markets, summary.eligible_markets) == (kind, 2, 2)
    assert [market.id for market in summary.markets] == selected


@pytest.mark.parametrize("fields", [
    {"description": "Different settlement."}, {"description": None},
    {"description": "2026-12-31 UTC and 2026-12-31 UTC."},
    {"question": "Will another signal happen by 2026-12-31 UTC?"},
    {"question": "Will the Signal happen by 2026-12-31 UTC?"},
    {"question": "Will the signal start by 2026-12-31 UTC?"},
    {"question": "Will the signal happen before 2026-12-31 UTC?"},
    {"question": "Will the signal be open by 2026-12-31 UTC?"},
    {"question": "Will happen by 2026-12-31 UTC?"},
    {"question": "Will the signal happen by 2026-12-31 UTC and ring twice?"},
    {"question": "Will the signal happen on 2026-12-31 UTC?"},
    {"question": "Will the signal happen by 2026-12-31T00:00Z?"},
])
def test_refuses_family_when_fixed_text_scale_or_descriptions_conflict(fields: WireObject) -> None:
    # Given conflicting evidence on an inactive original sibling.
    parent = date_parent()
    markets = children(parent)
    for child in markets:
        child["description"] = "Common settlement."
    markets[0].update({**fields, "active": False})
    # When recognition precedes eligibility filtering.
    summary = date_summary(parent)
    # Then the remaining quoted child cannot be promoted to binary or date_ladder.
    assert (summary.kind, [m.id for m in summary.markets]) == ("unknown", ["date-2"])


@pytest.mark.parametrize("bad_child", [False, {"question": []}, {"outcomes": []}])
def test_uses_unknown_when_original_sibling_is_structurally_unreadable(
    bad_child: JsonValue,
) -> None:
    # Given an intact deadline beside one unreadable original slot.
    parent = date_parent()
    parent["markets"] = [bad_child, children(parent)[1]]
    # When prepared without dropping raw slots.
    summary = date_summary(parent)
    # Then original multi-market identity survives with useful fallback.
    assert (summary.kind, summary.total_markets, [m.ordinal for m in summary.markets]) == (
        "unknown", 2, [2],
    )


@pytest.mark.parametrize("deadlines", [
    ("2027-01-01 UTC", "January 1, 2027 UTC"),
    ("2027-01-01T00:00Z", "2026-12-31T19:00-05:00"),
])
def test_uses_unknown_when_distinct_spellings_are_duplicate_semantic_nodes(
    deadlines: tuple[str, str],
) -> None:
    # Given equivalent instants spelled differently.
    parent = date_parent(deadlines)
    # When normalization compares semantic deadlines.
    summary = date_summary(parent)
    # Then duplicate nodes cannot prove a ladder.
    assert summary.kind == "unknown"


@pytest.mark.parametrize("location", ["parent", "child", "categorical", "duplicate-id"])
def test_refuses_ladder_when_negative_risk_or_duplicate_identity_contradicts_it(
    location: str,
) -> None:
    # Given nested dates with explicit mutually exclusive evidence or duplicate supplied IDs.
    parent = date_parent()
    markets = children(parent)
    targets = [parent] if location == "parent" else markets
    for target in targets:
        target["negRisk"] = True
    if location == "categorical":
        parent.update({"negRisk": True, "negRiskMarketID": "group"})
        for child, label in zip(markets, ("2026-12-31 UTC", "2027-01-01 UTC"), strict=True):
            child.update({"negRiskMarketID": "group", "groupItemTitle": label})
    if location == "duplicate-id":
        for child in markets:
            child.update({"id": "same", "negRisk": False})
    # When date and categorical evidence are evaluated independently.
    summary = date_summary(parent)
    # Then categorical precedence cannot hide a proven nested-date contradiction.
    assert summary.kind == "unknown"
    assert [m.id for m in summary.markets] == ([] if location == "duplicate-id"
                                              else ["date-2", "date-1"])


def test_uses_unknown_when_only_option_label_claims_utc_corroboration() -> None:
    # Given unzoned dates and an option label that is not a description.
    parent = date_parent(("2027-01-01", "2027-01-02"))
    for child in children(parent):
        child["groupItemTitle"] = "All deadlines are UTC."
    # When prepared.
    summary = date_summary(parent)
    # Then labels cannot provide the required description corroboration.
    assert summary.kind == "unknown"


@pytest.mark.parametrize("deadlines", [
    ("2027-01-01 UTC", "January 1, 2027 UTC"),
    ("2027-01-01 UTC", "2027-01-02T00:00Z"),
])
def test_uses_unknown_when_categorical_labels_hide_duplicate_or_mixed_date_nodes(
    deadlines: tuple[str, str],
) -> None:
    # Given valid absolute dates whose semantic nodes violate the date-family contract.
    parent = {**date_parent(deadlines), "negRisk": True, "negRiskMarketID": "group"}
    for child, label in zip(children(parent), deadlines, strict=True):
        child.update({"negRisk": True, "negRiskMarketID": "group", "groupItemTitle": label})
    # When category substitution also matches the cumulative question template.
    summary = date_summary(parent)
    # Then conflicting date evidence is preserved rather than hidden by category precedence.
    assert summary.kind == "unknown"
