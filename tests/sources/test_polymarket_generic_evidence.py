import pytest

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_parsing import parse_parent
from relay_engine.domain.polymarket_types import ParsedParent, ParseFailureSummary
from tests.sources.polymarket_parsing_fixture import quoted_market


@pytest.mark.parametrize("volume", ["bad", True, -1, float("inf"), float("nan"), {}, []])
def test_retains_quotes_when_child_volume_is_malformed(volume: JsonValue) -> None:
    # Given bad optional ranking metadata beside a healthy sibling.
    child = quoted_market({"volume24hr": volume})
    # When parsed.
    parent = parse_parent({"markets": [child, quoted_market()]})
    # Then volume alone is missing; structural and quote evidence remain usable.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 2
    assert parent.markets[0].volume_24hr is None
    assert parent.markets[0].issues == ("volume24hr",)
    assert parent.markets[0].quotes == parent.markets[1].quotes
    assert parent.markets[0].structure == parent.markets[1].structure


@pytest.mark.parametrize("volume", [0, 0.25, 10, None])
def test_preserves_ranking_metadata_when_volume_is_valid_or_absent(volume: JsonValue) -> None:
    # Given optional finite nonnegative volume.
    child = quoted_market({"volume24hr": volume})
    # When parsed.
    parent = parse_parent({"markets": [child, quoted_market()]})
    # Then zero remains distinct from missing volume without causing a parse report.
    assert isinstance(parent, ParsedParent)
    assert parent.markets[0].volume_24hr == volume
    assert parent.markets[1].volume_24hr is None and not parent.has_parse_defects


@pytest.mark.parametrize("field, value, defect", [
    ("active", False, False), ("closed", True, False), ("archived", True, False),
    ("acceptingOrders", False, False), ("active", None, False),
    ("closed", None, False), ("archived", None, False), ("acceptingOrders", None, False),
    ("active", 1, True), ("closed", "false", True),
    ("archived", "false", True), ("acceptingOrders", "true", True),
])
def test_retains_structure_when_status_is_ineligible_or_invalid(
    field: str, value: JsonValue, defect: bool,
) -> None:
    # Given a status that fails the strict four-flag rule.
    child = quoted_market({field: value})
    # When parsed.
    parent = parse_parent({"markets": [child, quoted_market()]})
    # Then status filtering cannot erase original structural evidence.
    assert isinstance(parent, ParsedParent)
    assert parent.total_markets == 2 and parent.eligible_markets == 1
    assert not parent.markets[0].status_eligible
    assert parent.markets[0].structure == parent.markets[1].structure
    assert parent.markets[0].quotes == parent.markets[1].quotes
    assert parent.has_parse_defects is defect


@pytest.mark.parametrize("field", ["active", "closed", "archived", "acceptingOrders"])
def test_refuses_status_eligibility_when_required_flag_is_missing(field: str) -> None:
    # Given one missing flag rather than a malformed value.
    child = quoted_market()
    del child[field]
    # When parsed.
    parent = parse_parent({"markets": [child]})
    # Then it cannot become an eligible quote by default.
    assert isinstance(parent, ParsedParent)
    assert parent.eligible_markets == 0 and not parent.has_parse_defects
    assert parent.markets[0].structure is not None


def test_excludes_all_duplicate_ids_when_even_unavailable_original_shares_id() -> None:
    # Given a duplicate on an unreadable original and two genuinely missing IDs.
    children: list[JsonValue] = [
        quoted_market({"id": " same ", "question": []}), quoted_market({"id": "same"}),
        quoted_market(), quoted_market({"id": " "}), quoted_market({"id": "SAME"}),
    ]
    # When parsed.
    parent = parse_parent({"markets": children})
    # Then every duplicate is excluded by metadata, while absent IDs remain unmanufactured.
    assert isinstance(parent, ParsedParent)
    assert parent.duplicate_market_ids == frozenset({"same"})
    assert [child.id for child in parent.markets] == ["same", "same", None, None, "SAME"]
    assert [child.ordinal for child in parent.markets] == [1, 2, 3, 4, 5]
    assert parent.total_markets == 5 and parent.eligible_markets == 3


def test_normalizes_structural_text_when_supplied_evidence_has_whitespace() -> None:
    # Given independent child and parent evidence, plus ignored auxiliary/specialty fields.
    child = quoted_market({
        "question": "  Will   Cafe\u0301\nlaunch? ", "description": "  Common\t rules. ",
        "groupItemTitle": " Cafe\u0301 ", "negRisk": True, "negRiskMarketID": " group ",
        "groupItemThreshold": [], "sortBy": {}, "endDate": [], "sportsMarketType": [],
    })
    # When parsed.
    parent = parse_parent({
        "description": " Parent   context. ", "negRisk": False, "negRiskMarketID": " other ",
        "sport": [], "electionType": {}, "markets": [child],
    })
    # Then fixed words remain intact and parent metadata does not fill child evidence.
    assert isinstance(parent, ParsedParent)
    structure = parent.markets[0].structure
    assert structure is not None
    assert (structure.question, structure.description, structure.group_item_title) == (
        "Will Caf\u00e9 launch?", "Common rules.", "Caf\u00e9",
    )
    assert structure.neg_risk is True and structure.neg_risk_market_id == "group"
    assert (parent.description, parent.neg_risk, parent.neg_risk_market_id) == (
        "Parent context.", False, "other",
    )
    assert not parent.has_parse_defects


@pytest.mark.parametrize("fields", [{}, {"markets": None}, {"markets": []}])
def test_preserves_empty_parent_when_markets_are_unavailable(fields: dict[str, JsonValue]) -> None:
    # Given missing, null or empty markets.
    # When parsed without requiring any child evidence.
    parent = parse_parent(fields)
    # Then an empty parent is distinct from a malformed parent header.
    assert isinstance(parent, ParsedParent)
    assert parent.markets == () and parent.total_markets == 0
    assert not parent.has_parse_defects


@pytest.mark.parametrize("fields", [
    {"markets": {}}, {"markets": "[]"}, {"markets": True}, {"slug": "../bad"},
    {"volume24hr": "bad"}, {"volume24hr": True}, {"volume24hr": -1},
    {"description": []}, {"active": 1}, {"negRisk": "true"}, {"negRiskMarketID": []},
])
def test_returns_parent_failure_when_consumed_header_or_container_is_invalid(
    fields: dict[str, JsonValue],
) -> None:
    # Given a parent-level consumed-field error.
    document: dict[str, JsonValue] = {"markets": [quoted_market()], **fields}
    # When parsed.
    parent = parse_parent(document)
    # Then only the parent detail parse fails, via the existing typed variant.
    assert isinstance(parent, ParseFailureSummary)


@pytest.mark.parametrize("fields", [{"active": False}, {"closed": True}, {"archived": True}])
def test_preserves_children_when_parent_explicitly_disallows_details(
    fields: dict[str, JsonValue],
) -> None:
    # Given an explicitly inactive parent whose child is otherwise eligible.
    # When parsed.
    parent = parse_parent({"markets": [quoted_market()], **fields})
    # Then downstream display gets a refusal flag without losing original child evidence.
    assert isinstance(parent, ParsedParent)
    assert not parent.details_allowed
    assert parent.total_markets == 1 and parent.markets[0].structure is not None


def test_preserves_absence_when_parent_has_text_but_child_fields_are_missing() -> None:
    # Given parent context that cannot substitute for absent child evidence.
    child = quoted_market({"question": None, "description": None, "groupItemTitle": " "})
    # When parsed.
    parent = parse_parent({"description": "Parent rules.", "markets": [child]})
    # Then quotes stay usable but child text is still explicitly absent.
    assert isinstance(parent, ParsedParent)
    structure = parent.markets[0].structure
    assert structure is not None
    assert (structure.question, structure.description, structure.group_item_title) == (None,) * 3
    assert parent.eligible_markets == 1 and not parent.has_parse_defects


def test_keeps_duplicate_metadata_without_parse_error_when_supplied_ids_repeat() -> None:
    # Given valid quoted children that repeat a supplied ID with NFC-equivalent spelling.
    children: list[JsonValue] = [
        quoted_market({"id": "Caf\u00e9"}), quoted_market({"id": "Cafe\u0301"}),
    ]
    # When parsed.
    parent = parse_parent({"markets": children})
    # Then duplicate exclusion is metadata disagreement, not malformed quote data.
    assert isinstance(parent, ParsedParent)
    assert parent.duplicate_market_ids == frozenset({"Caf\u00e9"})
    assert parent.total_markets == 2 and parent.eligible_markets == 0
    assert not parent.has_parse_defects


@pytest.mark.parametrize("identifier", [1, True, [], {}])
def test_preserves_quotes_when_supplied_id_has_invalid_type(identifier: JsonValue) -> None:
    # Given an invalid ID field that must not become a fabricated string ID.
    child = quoted_market({"id": identifier})
    # When parsed.
    parent = parse_parent({"markets": [child, quoted_market()]})
    # Then the field defect is recorded independently from complete quote evidence.
    assert isinstance(parent, ParsedParent)
    assert parent.markets[0].id is None and parent.markets[0].issues == ("id",)
    assert parent.markets[0].quotes == parent.markets[1].quotes
    assert parent.total_markets == 2 and parent.eligible_markets == 2
