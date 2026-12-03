from datetime import UTC, datetime
from decimal import Decimal

import pytest

from relay_engine.domain.models import MAX_EVENT_BYTES, SourceEvent, TextContent, TextSpan
from relay_engine.domain.polymarket import prepare_observation
from relay_engine.domain.polymarket_rendering import (
    ChildTitleReplacement,
    ParentTitleReplacement,
    render_replacements,
)
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import GenericSummary, MarketSummary, ProbabilityQuote
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


def test_renders_compact_spans_when_parent_has_three_selected_markets() -> None:
    # Given original ordinals, a safe slug and a mixture of binary and other options.
    page = prepare_page([{
        **binary_parent(), "title": 'Event <title> & "quoted"', "volume24hr": 6_555_000,
        "markets": [
            quoted_market("first", "Selected market heading", ("0.9315", "0.0685")),
            {**quoted_market("second", "Which signal?", ("0.3", "0.7")),
             "outcomes": ["Sound", "Light"]},
            {**quoted_market("third", "Other choice", ("0.7", "0.2")),
             "outcomes": ["Yes", "Maybe", "No"], "outcomePrices": ["0.7", "0.2", "0.1"]},
            {**quoted_market("closed"), "closed": True},
            {**quoted_market("paused"), "acceptingOrders": False},
        ],
    }, {"id": "unparsed", "title": "Unlinked title", "markets": {}}], now=datetime(2026, 12, 1,
                                                                                     tzinfo=UTC))
    # When the producer freezes and renders the observation.
    prepared = prepare_observation(page, None, MAX_EVENT_BYTES, tag_filter_enabled=True)
    content = prepared.original_batch.events[0].content
    # Then rich spans and the exact plain fallback share the same frozen values.
    assert isinstance(content, TextContent)
    assert content.text == (
        'Polymarket · TOP 10\n\n01 · Event <title> & "quoted" '
        '(https://polymarket.com/event/signal-arrival)\nVol：6.56M · Mkts：3/5\n'
        '- Selected market heading — 93.15%\n- Which signal? — Light 70.00%\n'
        '- Other choice — Yes 70.00%\n\n02 · Unlinked title'
    )
    assert content.presentation is not None
    assert content.presentation.spans == (
        TextSpan(text="Polymarket · TOP 10", bold=True), TextSpan(text="\n\n01 · "),
        TextSpan(text='Event <title> & "quoted"', bold=True,
                 url="https://polymarket.com/event/signal-arrival"),
        TextSpan(text="\nVol：6.56M · Mkts：3/5"),
        TextSpan(text="\n- Selected market heading — "), TextSpan(text="93.15%", bold=True),
        TextSpan(text="\n- Which signal? — Light "), TextSpan(text="70.00%", bold=True),
        TextSpan(text="\n- Other choice — Yes "), TextSpan(text="70.00%", bold=True),
        TextSpan(text="\n\n02 · "), TextSpan(text="Unlinked title", bold=True),
    )
    assert SourceEvent.model_validate_json(
        prepared.original_batch.events[0].model_dump_json(),
    ).content == content


@pytest.mark.parametrize(("outcomes", "prices", "label", "show", "suffix"), [
    (["Yes", "No"], ["0.1", "0.9"], "Yes", False, "10.00%"),
    ([" no ", " yEs "], ["0.9", "0.1"], "yEs", False, "10.00%"),
    (["Yes", "Maybe", "No"], ["0.7", "0.2", "0.1"], "Yes", True, "Yes 70.00%"),
    (["No", "Yes", "Other"], ["0.7", "0.2", "0.1"], "No", True, "No 70.00%"),
    (["Sound", "Light"], ["0.3", "0.7"], "Light", True, "Light 70.00%"),
])
def test_retains_label_provenance_when_outcomes_are_normalized(
    outcomes: list[str], prices: list[str], label: str, show: bool, suffix: str,
) -> None:
    # Given options whose selected label alone cannot establish binary provenance.
    page = prepare_page([{**binary_parent(), "markets": [{
        **quoted_market(), "outcomes": [*outcomes], "outcomePrices": [*prices],
    }]}], now=datetime(2026, 12, 1, tzinfo=UTC))
    # When original selection is frozen into render slots.
    prepared = prepare_observation(page, None, MAX_EVENT_BYTES)
    # Then the actual selected price and explicit provenance survive into shortening.
    details = page.parents[0].details
    assert isinstance(details, GenericSummary)
    assert details.markets[0].quote.label == label
    assert details.markets[0].show_outcome_label is show
    assert prepared.render_plan is not None
    child, = prepared.render_plan.parents[0].children
    assert (child.ordinal, child.outcome_label, child.show_outcome_label) == (1, label, show)
    replaced = render_replacements(prepared, (ParentTitleReplacement(
        1, "Signal", (ChildTitleReplacement(1, "Short heading"),),
    ),))
    content = replaced.events[0].content
    assert isinstance(content, TextContent)
    assert content.text.endswith("\n- Short heading — " + suffix)
    assert content.presentation is not None
    assert content.presentation.render_text() == content.text


@pytest.mark.parametrize(("volume", "expected"), [
    (0, "0"), (12.345, "12.34"), (12.355, "12.36"), (120.5, "120.5"),
    (1000, "1K"), (123450, "123.45K"), (999994, "999.99K"),
    (999995, "1M"), (6_555_000, "6.56M"), (999_995_000, "1B"),
    (1_234_500_000, "1.23B"),
])
def test_formats_volume_when_decimal_rounding_crosses_unit_boundaries(
    volume: float, expected: str,
) -> None:
    # Given a parseable parent with no displayable children and a known market total.
    page = prepare_page([{**binary_parent(), "volume24hr": volume, "markets": []}],
                        now=datetime(2026, 12, 1, tzinfo=UTC))
    # When rendered with metadata only.
    content = prepare_observation(page, None, MAX_EVENT_BYTES).original_batch.events[0].content
    # Then volume uses half-even Decimal rounding and market counts remain explicit.
    assert isinstance(content, TextContent)
    assert content.text.endswith(f"\nVol：{expected} · Mkts：0/0")


@pytest.mark.parametrize("slug", [None, "../bad", "", "https://evil.invalid", "a?b"])
def test_leaves_title_unlinked_when_slug_is_missing_or_invalid(slug: str | None) -> None:
    # Given absent or unsafe optional slug data.
    page = prepare_page([{**binary_parent(), "slug": slug, "volume24hr": None}],
                        now=datetime(2026, 12, 1, tzinfo=UTC))
    # When the producer builds the presentation.
    content = prepare_observation(page, None, MAX_EVENT_BYTES).original_batch.events[0].content
    # Then no URL can be synthesized from a title or an invalid slug.
    assert isinstance(content, TextContent)
    assert content.presentation is not None
    assert all(span.url is None for span in content.presentation.spans)
    assert "Vol：" not in content.text
    assert "01 · Signal arrival" in content.text


def test_counts_duplicate_presentation_bytes_when_admitting_optional_details() -> None:
    # Given identical safe linked cores with optional details fitting text but not serialized cap.
    now = datetime(2026, 12, 1, tzinfo=UTC)
    original_title = "Original title " + "x" * 400
    base = prepare_observation(prepare_page([{
        **binary_parent(), "title": original_title, "markets": [],
    }], now=now), None, MAX_EVENT_BYTES)
    base_event, = base.original_batch.events
    cap = len(base_event.model_dump_json().encode())
    page = prepare_page([{**binary_parent(), "title": original_title}], now=now)
    prepared = prepare_observation(page, None, cap)
    original_content = prepared.original_batch.events[0].content
    assert isinstance(original_content, TextContent)
    assert original_content.text == (
        f"Polymarket · TOP 10\n\n01 · {original_title} "
        "(https://polymarket.com/event/signal-arrival)"
    )
    assert prepared.render_plan is not None
    # When full selected labels are shortened under the same serialized cap.
    candidate = render_replacements(prepared, (ParentTitleReplacement(
        1, "Signal", (ChildTitleReplacement(1, "Short heading"),),
    ),))
    # Then shortening frees serialized space for the complete selected detail block.
    content = candidate.events[0].content
    assert isinstance(content, TextContent)
    assert content.text == (
        "Polymarket · TOP 10\n\n01 · Signal (https://polymarket.com/event/signal-arrival)"
        "\nVol：120.5 · Mkts：1/1\n- Short heading — 25.50%"
    )
    assert len(candidate.events[0].model_dump_json().encode()) <= cap


def test_defaults_to_showing_label_when_summary_has_no_binary_provenance() -> None:
    # Given a summary constructed without explicit binary evidence.
    market = MarketSummary(1, "choice", "Question", ProbabilityQuote("Yes", Decimal("0.7")))
    # When the default provenance is inspected.
    show = market.show_outcome_label
    # Then a literal Yes alone cannot hide the outcome.
    assert show is True
