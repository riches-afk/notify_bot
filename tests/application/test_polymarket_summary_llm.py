import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.models import TextContent
from tests.application.polymarket_summary_llm_fixture import (
    Reports,
    Service,
    ineligible_observations,
    observation,
    reply,
    reply_text,
)


class PolymarketSummaryGuardTests(IsolatedAsyncioTestCase):
    async def test_preserves_identity_without_call_or_report_when_observation_is_ineligible(
        self,
    ) -> None:
        # Given each independent reason that there is no title work.
        service, reports = Service(), Reports()
        for prepared in ineligible_observations():
            # When optional completion is requested.
            result = await shorten_observation(
                prepared, service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, system_prompt="Test policy",
            )
            # Then it is a silent identity operation without inference dependencies.
            self.assertIs(result, prepared.original_batch)
        self.assertEqual(service.calls, [])
        self.assertEqual(reports.items, [])

    async def test_reports_once_without_call_when_prompt_exceeds_input_cap(self) -> None:
        # Given source-renderable text whose JSON escaping exceeds the request cap.
        prepared, service, reports = observation(oversized=True), Service(), Reports()
        # When the request builder rejects the input before LLM admission.
        with patch(
            "relay_engine.application.polymarket_summary.monotonic", side_effect=[10, 10.125],
        ):
            result = await shorten_observation(
                prepared, service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, system_prompt="Test policy",
            )
        # Then the original survives, with one measured, safe report and no call.
        self.assertIs(result, prepared.original_batch)
        self.assertEqual(service.calls, [])
        report, = reports.items
        self.assertEqual((report.source_id, report.code), ("feed", "summary_shortening_fallback"))
        detail = report.detail
        assert detail is not None
        self.assertEqual((detail.stage, detail.failure_code), ("input", "input_limit"))
        self.assertEqual((detail.parent_count, detail.child_count), (1, 0))
        assert detail.input_bytes is not None
        self.assertGreater(detail.input_bytes, 32768)
        self.assertIsNone(detail.reply_bytes)
        self.assertIsNone(detail.attempts)
        self.assertEqual(detail.duration_ms, 125)

    async def test_logs_safe_fallback_when_reporter_is_absent(self) -> None:
        # Given the same expected input failure without a telemetry reporter.
        prepared, service = observation(oversized=True), Service()
        # When the fallback decision is made.
        with self.assertLogs("relay_engine.application.polymarket_summary", level="ERROR") as logs:
            result = await shorten_observation(
                prepared, service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=None, system_prompt="Test policy",
            )
        # Then exactly one safe record explains the fallback without payload or traceback.
        self.assertIs(result, prepared.original_batch)
        record, = logs.records
        self.assertIn("summary_shortening_fallback", record.getMessage())
        self.assertIn("input_limit", record.getMessage())
        self.assertNotIn("\x01", record.getMessage())
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.stack_info)


class PolymarketSummaryReplyTests(IsolatedAsyncioTestCase):
    async def test_shortens_one_digest_and_preserves_metadata_when_reply_is_valid(self) -> None:
        # Given an eligible digest and one real public reply value.
        prepared, service, reports = observation(), Service(), Reports()
        service.result = reply(reply_text())
        original = prepared.original_batch.model_dump_json()
        # When the single logical completion succeeds.
        result = await shorten_observation(
            prepared, service, node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, system_prompt="Test policy",
        )
        # Then only the visible titles change; every identity and quote survives.
        content = result.events[0].content
        assert isinstance(content, TextContent)
        self.assertEqual(content.text,
                         "Polymarket · TOP 10\n\n01 · 2027 French presidential election winner\n"
                         "- Camille Dupont — 60.00%\n- Alex Martin — 40.00%")
        self.assertIsNotNone(content.presentation)
        self.assertEqual(result.events[0].model_dump(exclude={"content"}),
                         prepared.original_batch.events[0].model_dump(exclude={"content"}))
        self.assertEqual((result.has_checkpoint, result.checkpoint),
                         (prepared.original_batch.has_checkpoint,
                          prepared.original_batch.checkpoint))
        self.assertEqual(prepared.original_batch.model_dump_json(), original)
        (prompt, system, node), = service.calls
        self.assertEqual((system, node), ("Test policy", "summary"))
        request = json.loads(prompt)
        self.assertEqual([child["id"] for child in request["markets"]], [7, 2])
        self.assertEqual(reports.items, [])

    async def test_returns_original_without_report_when_all_titles_are_unchanged(self) -> None:
        # Given a complete unchanged response.
        prepared, service, reports = observation(), Service(), Reports()
        service.result = reply(reply_text(unchanged=True))
        # When the validator accepts the unchanged patch.
        result = await shorten_observation(
            prepared, service, node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, system_prompt="Test policy",
        )
        # Then identity is preserved without treating the result as a failure.
        self.assertIs(result, prepared.original_batch)
        self.assertEqual(len(service.calls), 1)
        self.assertEqual(reports.items, [])

    async def test_reports_once_and_never_repairs_when_reply_is_incomplete_or_invalid(self) -> None:
        # Given one representative failure at each application-owned reply handoff.
        cases = (
            (reply(reply_text(), complete=False), "reply", "incomplete_reply"),
            (reply(reply_text(), finish_reason="length"), "reply", "incomplete_reply"),
            (reply("{private-output-canary"), "json", "invalid_json"),
        )
        for returned, stage, code in cases:
            with self.subTest(stage=stage, code=code):
                prepared, service, reports = observation(), Service(), Reports()
                service.result = returned
                # When one reply is rejected, including parseable truncated replies.
                result = await shorten_observation(
                    prepared, service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, system_prompt="Test policy",
                )
                # Then fallback is whole-batch identity, with actual UTF-8 measurements.
                self.assertIs(result, prepared.original_batch)
                self.assertEqual(len(service.calls), 1)
                report, = reports.items
                detail = report.detail
                assert detail is not None
                self.assertEqual((detail.stage, detail.failure_code), (stage, code))
                prompt, system, _ = service.calls[0]
                assert system is not None
                self.assertEqual(detail.input_bytes, len((system + prompt).encode("utf-8")))
                self.assertEqual(detail.reply_bytes, len(returned.text.encode("utf-8")))
                self.assertEqual((detail.parent_count, detail.child_count), (1, 2))
                self.assertNotIn("private-", repr(report))

    async def test_preserves_safe_failure_location_when_pure_validation_rejects_reply(self) -> None:
        # Given typed failures at the pure validator's application boundary.
        from relay_engine.domain.polymarket_shortening_errors import (
            SummaryShorteningDetail,
            SummaryShorteningError,
        )

        issues = (
            SummaryShorteningDetail(stage="schema", failure_code="schema_invalid", field="title",
                                    parent_slot=1),
            SummaryShorteningDetail(stage="label", failure_code="label_expanded", field="label",
                                    parent_slot=1, child_slot=2),
            SummaryShorteningDetail(stage="render", failure_code="render_limit",
                                    field="serialized_event", parent_slot=1),
        )
        for issue in issues:
            prepared, service, reports = observation(), Service(), Reports()
            service.result = reply(reply_text())
            # When pure validation reports one deterministic safe issue.
            with (self.subTest(stage=issue.stage), patch(
                "relay_engine.domain.polymarket_shortening.parse_shortening_reply",
                side_effect=SummaryShorteningError(issue),
            )):
                result = await shorten_observation(
                    prepared, service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, system_prompt="Test policy",
                )
                # Then the whole original returns and the exact safe issue location survives.
                self.assertIs(result, prepared.original_batch)
                report, = reports.items
                detail = report.detail
                assert detail is not None
                self.assertEqual((detail.stage, detail.failure_code, detail.field,
                                  detail.parent_slot, detail.child_slot),
                                 (issue.stage, issue.failure_code, issue.field,
                                  issue.parent_slot, issue.child_slot))
                self.assertEqual(len(service.calls), 1)

    async def test_propagates_observer_fault_when_fallback_report_is_rejected(self) -> None:
        # Given a reporter that raises an unexpected observer failure.
        from relay_engine.contracts.polling import PollingReport

        fault = RuntimeError("observer defect")

        class BrokenReporter:
            def emit(self, report: PollingReport) -> None:
                raise fault

        # When the input fails and the observer is called.
        with self.assertRaises(RuntimeError) as raised:
            await shorten_observation(
                observation(oversized=True), Service(), node="summary", timeout_seconds=1,
                source_id="feed", reporter=BrokenReporter(), system_prompt="Test policy",
            )
        # Then the fault propagates rather than manufacturing a successful fallback.
        self.assertIs(raised.exception, fault)
