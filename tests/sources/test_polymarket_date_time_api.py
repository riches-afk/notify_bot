from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_classification import classify_event
from relay_engine.domain.polymarket_dates import AbsoluteDeadline, parse_absolute_deadline
from relay_engine.domain.polymarket_parsing import parse_parent
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.domain.polymarket_types import ParsedParent
from tests.sources.polymarket_date_fixture import date_parent, date_summary


class UnspecifiedOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> None:
        return None


@pytest.mark.parametrize("document", [[], [{"id": "broken", "markets": False}], False])
@pytest.mark.parametrize("zone", [None, UnspecifiedOffset()])
def test_raises_caller_error_when_prepare_time_is_naive_even_without_readable_parents(
    document: JsonValue, zone: tzinfo | None,
) -> None:
    # Given a naive time, including tzinfo objects that cannot specify an offset.
    now = datetime(2027, 1, 1, tzinfo=zone)
    # When preparation is called, before provider parsing or optional fallback.
    with pytest.raises(ValueConstraintError, match="aware"):
        prepare_page(document, now=now)
    # Then the caller error is not converted to provider fallback.


def test_raises_caller_error_when_direct_classifier_time_is_naive() -> None:
    # Given a valid parsed family and an invalid caller time.
    parent = parse_parent(date_parent())
    assert isinstance(parent, ParsedParent)
    # When the classifier is used directly.
    with pytest.raises(ValueConstraintError, match="aware"):
        classify_event(parent, now=datetime(2027, 1, 1), parent_title="Display only")
    # Then provider parsing cannot hide the caller error.


def test_compares_instants_when_observation_time_has_a_non_utc_offset() -> None:
    # Given local observation time equal to a by timestamp in UTC.
    now = datetime(2027, 1, 1, 1, tzinfo=timezone(timedelta(hours=1)))
    # When classified using the required aware observation time.
    summary = date_summary(date_parent(("2027-01-01T00:00Z", "2028-01-01T00:00Z")), now)
    # Then aware offset equality preserves timestamp by inclusivity.
    assert (summary.kind, [m.id for m in summary.markets]) == ("date_ladder", ["date-1", "date-2"])
    assert now.astimezone(UTC) == datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("text", ["2027-01-01T01:00+01:00", "2026-12-31T19:00-05:00"])
def test_returns_utc_value_when_reusable_absolute_parser_receives_offset_timestamp(
    text: str,
) -> None:
    # Given different explicit offsets representing the same instant.
    expected = datetime(2027, 1, 1, tzinfo=UTC)
    # When the absolute parser used by family evidence parses a window.
    deadline = parse_absolute_deadline(text, descriptions=(), evidence=())
    # Then the stored semantic value is normalized UTC, preserving its timestamp scale.
    assert deadline == AbsoluteDeadline(expected, "timestamp")
    assert deadline.instant.tzinfo is UTC
