from collections.abc import Callable
from functools import partial
from io import StringIO
from itertools import product
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import PrivatePollingReport, common, parsed


class PolymarketParseJsonTests(IsolatedAsyncioTestCase):
    async def test_keeps_safe_error_when_info_or_error_threshold_is_configured(self) -> None:
        """Given private report internals; When published; Then expose only fixed safe fields."""
        levels: tuple[LogLevel, ...] = ("INFO", "ERROR")
        for level, ordinal in product(levels, (10, 100)):
            stream = StringIO()
            report = PrivatePollingReport("top10", "parent_parse_fallback", parent_ordinal=ordinal)

            async with open_json_logger(level, stream=stream) as writer:
                await writer.publish((report,), timestamp_ms=1234)

            self.assertEqual(parsed(stream), [common("polling", "ERROR") | {
                "source_id": "top10", "code": "parent_parse_fallback",
                "error_code": "optional_details_invalid", "parent_ordinal": ordinal,
            }])

    def test_rejects_ordinal_when_fallback_position_is_not_a_safe_integer(self) -> None:
        """Given unsafe ordinals; When constructing reports; Then reject without raw formatting."""
        create: Callable[..., PollingReport] = partial(
            PollingReport, "top10", "parent_parse_fallback",
        )
        for ordinal in (None, True, False, 0, 101, -1, 1.0, 100.0):
            with self.subTest(ordinal=ordinal), self.assertRaises(ValueConstraintError):
                create(parent_ordinal=ordinal)

    def test_rejects_fallback_context_when_reason_or_backlog_is_supplied(self) -> None:
        """Given optional fallback context; When mixed with failure fields; Then reject it."""
        with self.assertRaises(ValueConstraintError):
            PollingReport("top10", "parent_parse_fallback", "mapping", parent_ordinal=1)
        with self.assertRaises(ValueConstraintError):
            PollingReport("top10", "parent_parse_fallback", backlog=0, parent_ordinal=1)

    def test_preserves_positional_fields_when_old_report_construction_is_used(self) -> None:
        """Given an existing positional call; When constructing; Then preserve reason/backlog."""
        report = PollingReport("feed", "poll_failed", "mapping", 9)

        self.assertEqual((report.reason, report.backlog, report.parent_ordinal),
                         ("mapping", 9, None))

    def test_rejects_ordinal_when_report_is_not_a_parent_fallback(self) -> None:
        """Given a poll success; When a parent ordinal is supplied; Then reject irrelevant data."""
        with self.assertRaises(ValueConstraintError):
            PollingReport("top10", "poll_ok", parent_ordinal=1)
