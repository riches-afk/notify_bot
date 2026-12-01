import asyncio
from itertools import product
from typing import get_args
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError, LlmErrorCode
from relay_engine.domain.polymarket_rendering import ParentTitleSlot
from tests.application.polymarket_summary_llm_fixture import (
    Reports,
    Service,
    observation,
    reply,
    reply_text,
    settle,
)
from tests.application.source_runner_fixture import turn


class PolymarketSummaryFailureTests(IsolatedAsyncioTestCase):
    async def test_preserves_original_with_safe_details_when_service_raises_llm_error(self) -> None:
        # Given every promised classified execution outcome from the real public error type.
        codes: tuple[LlmErrorCode, ...] = get_args(LlmErrorCode.__value__)
        for code, status in product(codes, (None, 429)):
            with self.subTest(code=code, status=status):
                prepared, service, reports = observation(), Service(), Reports()
                service.error = LlmError(code=code, status_code=status)
                # When complete raises a classified error without application retries.
                result = await shorten_observation(
                    prepared, service, node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, system_prompt="Test policy",
                )
                # Then one identity fallback copies only permitted observed scalar fields.
                self.assertIs(result, prepared.original_batch)
                self.assertEqual(len(service.calls), 1)
                report, = reports.items
                detail = report.detail
                assert detail is not None
                self.assertEqual((detail.stage, detail.failure_code), ("call", "llm_error"))
                self.assertEqual((detail.code, detail.status_code, detail.attempts,
                                  detail.retryable, detail.stop_reason, detail.last_error_code,
                                  detail.retry_after_seconds),
                                 (code, status, None, None, None, None, None))
                self.assertEqual((detail.parent_count, detail.child_count), (1, 2))
                self.assertIsNone(detail.reply_bytes)

    async def test_propagates_identity_without_report_when_service_raises_unexpected_fault(
        self,
    ) -> None:
        # Given unowned timeout and programming faults.
        for fault in (TimeoutError("foreign timeout"), RuntimeError("private-fault-canary")):
            with self.subTest(fault=type(fault)):
                prepared, service, reports = observation(), Service(), Reports()
                service.error = fault
                # When the service raises before the integration deadline expires.
                with self.assertRaises(type(fault)) as raised:
                    await shorten_observation(
                        prepared, service, node="summary", timeout_seconds=1,
                        source_id="feed", reporter=reports, system_prompt="Test policy",
                    )
                # Then its original identity propagates and no fallback is announced.
                self.assertIs(raised.exception, fault)
                self.assertEqual(len(service.calls), 1)
                self.assertEqual(reports.items, [])

    async def test_drains_before_identity_fallback_when_owned_deadline_expires(self) -> None:
        # Given a completion that delays physical finish after cancellation.
        prepared, service, reports = observation(), Service(), Reports()
        service.blocked = True
        service.result = reply(reply_text())
        before = asyncio.all_tasks()
        # When the owned deadline cancels the one admitted completion.
        running = asyncio.create_task(shorten_observation(
            prepared, service, node="summary", timeout_seconds=0.01,
            source_id="feed", reporter=reports, system_prompt="Test policy",
        ))
        self.addAsyncCleanup(settle, service, running)
        try:
            await asyncio.wait_for(service.cancel_requested.wait(), 5)
            self.assertFalse(running.done())
            self.assertEqual(reports.items, [])
        finally:
            service.release.set()
        result = await asyncio.wait_for(running, 5)
        # Then fallback occurs only after physical completion, with no fabricated attempts.
        self.assertTrue(service.finished.is_set())
        self.assertIs(result, prepared.original_batch)
        self.assertEqual((len(service.calls), service.cancellations), (1, 1))
        self.assertEqual(asyncio.all_tasks(), before)
        report, = reports.items
        detail = report.detail
        assert detail is not None
        self.assertEqual((detail.stage, detail.failure_code), ("call", "call_timeout"))
        self.assertIsNone(detail.attempts)
        self.assertEqual(detail.reply_bytes, len(reply_text().encode("utf-8")))

    async def test_drains_without_fallback_when_external_cancellation_is_repeated(self) -> None:
        # Given both ordinary cancellation and cancellation during owned-timeout cleanup.
        for timeout in (10, 0.01):
            with self.subTest(timeout=timeout):
                prepared, service, reports = observation(), Service(), Reports()
                service.blocked = True
                service.result = reply(reply_text())
                before = asyncio.all_tasks()
                running = asyncio.create_task(shorten_observation(
                    prepared, service, node="summary", timeout_seconds=timeout,
                    source_id="feed", reporter=reports, system_prompt="Test policy",
                ))
                self.addAsyncCleanup(settle, service, running)
                try:
                    await asyncio.wait_for(service.entered.wait(), 5)
                    if timeout == 10:
                        running.cancel()
                    await asyncio.wait_for(service.cancel_requested.wait(), 5)
                    # When more caller cancellations arrive while SDK cleanup is blocked.
                    for _ in range(3):
                        running.cancel()
                        await turn()
                        self.assertFalse(running.done())
                        self.assertFalse(service.finished.is_set())
                        self.assertEqual(reports.items, [])
                finally:
                    service.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
                # Then cancellation propagates after physical drain with zero fallback.
                self.assertTrue(service.finished.is_set())
                self.assertEqual((len(service.calls), service.cancellations), (1, 1))
                self.assertEqual(reports.items, [])
                self.assertEqual(asyncio.all_tasks(), before)

    async def test_propagates_late_fault_when_cancelled_call_finishes_with_a_bug(self) -> None:
        # Given an unexpected error discovered during physical cleanup after owned timeout.
        faults = (RuntimeError("late SDK cleanup defect"), TimeoutError("late foreign timeout"))
        for fault in faults:
            with self.subTest(fault=type(fault)):
                service, reports = Service(), Reports()
                service.blocked = True
                service.error = fault
                running = asyncio.create_task(shorten_observation(
                    observation(), service, node="summary", timeout_seconds=0.01,
                    source_id="feed", reporter=reports, system_prompt="Test policy",
                ))
                self.addAsyncCleanup(settle, service, running)
                # When the cancelled operation is physically released and raises that defect.
                try:
                    await asyncio.wait_for(service.cancel_requested.wait(), 5)
                finally:
                    service.release.set()
                with self.assertRaises(type(fault)) as raised:
                    await asyncio.wait_for(running, 5)
                # Then the fault retains identity, without reporting a recoverable timeout.
                self.assertIs(raised.exception, fault)
                self.assertTrue(service.finished.is_set())
                self.assertEqual(reports.items, [])

    async def test_propagates_foreign_timeout_when_pure_work_exceeds_owned_budget(self) -> None:
        # Given an unrelated timeout discovered after the owned budget has elapsed.
        service, reports = Service(), Reports()
        fault = TimeoutError("foreign input fault")
        loop = asyncio.get_running_loop()
        monotonic = loop.time
        elapsed = 0.0

        def build(parent: ParentTitleSlot, *, system_prompt: str) -> str:
            nonlocal elapsed
            elapsed = 2.0
            raise fault

        # When the original fault is observed while physically settling the child task.
        with (patch.object(loop, "time", side_effect=lambda: monotonic() + elapsed),
              patch("relay_engine.domain.polymarket_shortening.build_shortening_prompt", build),
              self.assertRaises(TimeoutError) as raised):
            await shorten_observation(
                observation(), service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, system_prompt="Test policy",
            )
        # Then timeout provenance preserves identity with no inference or fallback.
        self.assertIs(raised.exception, fault)
        self.assertEqual(service.calls, [])
        self.assertEqual(reports.items, [])

    async def test_includes_pure_work_when_deadline_expires_during_prompt_build(self) -> None:
        # Given a real prompt build that consumes the integration's entire monotonic budget.
        from relay_engine.domain.polymarket_shortening import build_shortening_prompt

        prepared, service, reports = observation(oversized=True), Service(), Reports()
        loop = asyncio.get_running_loop()
        monotonic = loop.time
        elapsed = 0.0

        def build(parent: ParentTitleSlot, *, system_prompt: str) -> str:
            nonlocal elapsed
            elapsed = 2.0
            return build_shortening_prompt(parent, system_prompt=system_prompt)

        # When synchronous pure work crosses the deadline before a reply can settle.
        with (patch.object(loop, "time", side_effect=lambda: monotonic() + elapsed),
              patch("relay_engine.domain.polymarket_shortening.build_shortening_prompt", build)):
            result = await shorten_observation(
                prepared, service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, system_prompt="Test policy",
            )
        # Then the elapsed pure work selects timeout fallback rather than a successful patch.
        report, = reports.items
        assert report.detail is not None
        self.assertEqual(report.detail.failure_code, "call_timeout")
        self.assertEqual(service.calls, [])
        self.assertIs(result, prepared.original_batch)

    async def test_propagates_pure_fault_when_prompt_build_fails_unexpectedly(self) -> None:
        # Given a programming fault at the pure input boundary.
        service, reports = Service(), Reports()
        fault = RuntimeError("private-input-defect-canary")
        # When prompt construction raises an unclassified exception.
        with (patch("relay_engine.domain.polymarket_shortening.build_shortening_prompt",
                    side_effect=fault), self.assertRaises(RuntimeError) as raised):
            await shorten_observation(
                observation(), service, node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, system_prompt="Test policy",
            )
        # Then its identity propagates without a fallback or service admission.
        self.assertIs(raised.exception, fault)
        self.assertEqual(service.calls, [])
        self.assertEqual(reports.items, [])
