from decimal import Decimal

import pytest

from relay_engine.domain.models import JsonValue
from tests.sources.polymarket_date_fixture import children
from tests.sources.polymarket_numeric_fixture import numeric_parent, numeric_summary
from tests.sources.polymarket_summary_fixture import WireObject


@pytest.mark.parametrize(("left", "right", "expected"), [
    ("by 2027-01-01T00:00Z", "by 2026-12-31T19:00-05:00",
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("on 2027-01-01 UTC", "on January 1, 2027 UTC",
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("by 2027-01-01T00:00Z", "by 2027-01-01T00:00+01:00",
     ("unknown", [("numeric-2", Decimal("0.2")), ("numeric-1", Decimal("0.1"))])),
])
def test_compares_explicit_windows_when_deadline_spellings_or_offsets_differ(
    left: str, right: str, expected: tuple[str, list[tuple[str, Decimal]]],
) -> None:
    # Given equivalent spellings or equal local dates with different explicit offsets.
    parent = numeric_parent(window=left)
    children(parent)[1]["question"] = f"Will Signal 42 be above 200 {right}?"
    # When common windows use the shared absolute-deadline parser.
    summary = numeric_summary(parent)
    # Then only semantic window equality proves a family; actual quotes remain unchanged.
    assert (summary.kind, [(m.id, m.quote.price) for m in summary.markets]) == expected


@pytest.mark.parametrize("location", ["parent", "children"])
def test_uses_description_utc_when_common_numeric_window_is_a_bare_calendar_date(
    location: str,
) -> None:
    # Given explicit year and exact parent/common-child timezone corroboration.
    parent = numeric_parent(window="by 2027-01-01")
    for target in ([parent] if location == "parent" else children(parent)):
        target["description"] = "All deadlines are UTC."
    # When numeric evidence reuses the absolute parser's corroboration contract.
    summary = numeric_summary(parent)
    # Then no domain clock or endDate repair is needed.
    assert summary.kind == "numeric_ladder"


@pytest.mark.parametrize("fields", [
    {"question": "Will Signal 43 be above 100 by 2027-01-01 UTC?"},
    {"question": "Will signal 42 be above 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be over 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be at least 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be below 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 finish above 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100 on 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100 by 2027-01-02 UTC?"},
    {"question": "Will Signal 42 be above 100 by 2027-01-01T00:00Z?"},
    {"question": "Will Signal 42 be above 100 bps by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above $100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100?"},
    {"question": "Will Signal 42 reach 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 reach at least 100 on 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be equal to 100 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100 to 150 by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100ms by 2027-01-01 UTC?"},
    {"question": "Will Signal 42 be above 100 by tomorrow?"},
    {"question": "Will Signal 42 be above 100 by 2027-01-01?"},
    {"question": "Will Signal 42 be above 100 by 2027-01-01 UTC and stay open?"},
    {"description": "Different settlement."}, {"description": None},
    {"description": "100 and 100 determine settlement."},
    {"description": "Resolve at 1000."},
    {"groupItemTitle": "All deadlines are ET."},
    {"outcomes": ["Up", "Down"]}, {"question": None},
])
def test_refuses_numeric_family_when_inactive_original_sibling_has_conflicting_evidence(
    fields: WireObject,
) -> None:
    # Given a quoted sibling plus incompatible original fixed text, quantity, window or rules.
    parent = numeric_parent()
    for child in children(parent):
        child["description"] = "Common settlement."
    children(parent)[0].update({**fields, "active": False})
    # When recognition includes original children independently of eligibility.
    summary = numeric_summary(parent)
    # Then healthy quotes remain useful unknown output, never a promoted binary/numeric family.
    assert (summary.kind, [m.id for m in summary.markets]) == ("unknown", ["numeric-2"])


@pytest.mark.parametrize(("left", "right", "expected"), [
    (None, None,
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("Common rules.", "Common rules.",
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("Resolve above $100k at the published close.",
     "Resolve above $200k at the published close.",
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("The possible thresholds are $100k and $200k.",
     "The possible thresholds are $100k and $200k.",
     ("numeric_ladder", [("numeric-1", Decimal("0.1")), ("numeric-2", Decimal("0.2"))])),
    ("$100k $100k $200k $200k.", "$100k $100k $200k $200k.",
     ("unknown", [("numeric-2", Decimal("0.2")), ("numeric-1", Decimal("0.1"))])),
])
def test_accepts_descriptions_when_only_one_verified_quantity_span_varies(
    left: str | None, right: str | None, expected: tuple[str, list[tuple[str, Decimal]]],
) -> None:
    # Given absent, identical or single verified quantity-substituted descriptions.
    parent = numeric_parent(("$100k", "$200k"))
    for child, description in zip(children(parent), (left, right), strict=True):
        child["description"] = description
    # When only the proven variable quantity is replaceable.
    summary = numeric_summary(parent)
    # Then common descriptions preserve the numeric family.
    assert (
        summary.kind, [(market.id, market.quote.price) for market in summary.markets],
    ) == expected


@pytest.mark.parametrize("quantities", [
    ("100k", "100,000"), ("+100.0", "100"), ("-0", "0"),
])
def test_refuses_numeric_family_when_distinct_literals_are_equal_decimal_thresholds(
    quantities: tuple[str, ...],
) -> None:
    # Given semantically duplicate thresholds, regardless of literal formatting or metadata.
    parent = numeric_parent(quantities)
    # When compared as exact Decimal values.
    summary = numeric_summary(parent)
    # Then duplicates cannot establish distinct ladder nodes.
    assert summary.kind == "unknown"


@pytest.mark.parametrize("quantities", [("100 bps", "200 BPS"), ("$100", "200"),
                                         ("100%", "200 bps"), ("100 m", "200 ms")])
def test_refuses_numeric_family_when_unit_identity_differs(quantities: tuple[str, ...]) -> None:
    # Given different literal units, even when a human might assume a conversion.
    parent = numeric_parent(quantities)
    # When semantic keys retain marker identity.
    summary = numeric_summary(parent)
    # Then neither case folding nor currency/percentage conversion merges them.
    assert summary.kind == "unknown"


@pytest.mark.parametrize("bad_child", [False, {"question": []}, {"outcomes": []}])
def test_refuses_numeric_family_when_original_structure_is_unreadable(bad_child: JsonValue) -> None:
    # Given a valid numeric sibling beside a structurally defective original slot.
    parent = numeric_parent()
    parent["markets"] = [bad_child, children(parent)[1]]
    # When the original list is classified without dropping slots.
    summary = numeric_summary(parent)
    # Then raw totals/provenance remain and the surviving quote is unknown.
    assert (summary.kind, summary.total_markets, [m.ordinal for m in summary.markets]) == (
        "unknown", 2, [2],
    )


@pytest.mark.parametrize("location", ["parent", "child", "duplicate-id"])
def test_refuses_numeric_family_when_negative_risk_or_duplicate_ids_contradict_it(
    location: str,
) -> None:
    # Given an otherwise valid numeric family with independent contradictory metadata.
    parent = numeric_parent()
    markets = children(parent)
    if location == "duplicate-id":
        for child in markets:
            child["id"] = "same"
    else:
        (parent if location == "parent" else markets[0])["negRisk"] = True
    # When original evidence precedes representative selection.
    summary = numeric_summary(parent)
    # Then no ladder is recognized and duplicate supplied IDs remain excluded from fallback.
    assert (summary.kind, [m.id for m in summary.markets]) == (
        "unknown", [] if location == "duplicate-id" else ["numeric-2", "numeric-1"],
    )


@pytest.mark.parametrize("labels", [
    ("100", "200"), ("100k", "100,000"), ("100 bps", "200 ms"),
    ("100", "200 to 300"), ("100 by 2027-01-01 UTC", "200 by 2028-01-01 UTC"),
    ("be above 100 by 2027-01-01 UTC", "happen by 2027-01-02 UTC"),
])
def test_uses_unknown_when_categorical_substitution_hides_numeric_or_mixed_evidence(
    labels: tuple[str, str],
) -> None:
    # Given a complete mutually exclusive group that can replace a numeric/mixed variable span.
    parent = {**numeric_parent(), "negRisk": True, "negRiskMarketID": "group"}
    for child, label in zip(children(parent), labels, strict=True):
        question = (f"Will Signal 42 {label}?" if label.startswith(("be ", "happen "))
                    else f"Will Signal 42 be above {label}?" if " by " in label
                    else f"Will Signal 42 be above {label} by 2027-01-01 UTC?")
        child.update({"question": question, "groupItemTitle": label,
                      "negRisk": True, "negRiskMarketID": "group"})
    # When categorical, numeric and date evidence are derived independently.
    summary = numeric_summary(parent)
    # Then invalid duplicates/mixed nodes still contradict category precedence.
    assert summary.kind == "unknown"
