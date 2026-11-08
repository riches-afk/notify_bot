from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import FrozenInstanceError, fields
from inspect import iscoroutinefunction
from types import NoneType
from typing import Literal, assert_type, get_type_hints
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.contracts.streaming import (
    ClosableSourceIterator,
    StreamingPolicyProvider,
    StreamReport,
    StreamReporter,
)
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceErrorCode
from relay_engine.domain.streaming import FrameRejectionReason, StreamPolicy


class IteratorWithoutClose:
    def __aiter__(self) -> "IteratorWithoutClose":
        return self

    async def __anext__(self) -> SourceBatch:
        raise StopAsyncIteration


class PolicyProvider:
    @property
    def streaming_policy(self) -> StreamPolicy:
        return StreamPolicy("checkpoint", 17)


class RecordingStreamReporter:
    def __init__(self) -> None:
        self.reports: list[StreamReport] = []

    def emit(self, report: StreamReport) -> None:
        self.reports.append(report)


class StreamingContractTests(TestCase):
    def test_rejects_iterator_when_cleanup_is_unavailable(self) -> None:
        """Given an otherwise iterable source; When narrowing; Then require explicit cleanup."""
        iterator: AsyncIterator[SourceBatch] = IteratorWithoutClose()

        accepted = isinstance(iterator, ClosableSourceIterator)

        self.assertFalse(accepted)

    def test_rejects_iterator_when_iteration_is_unavailable(self) -> None:
        """Given a noniterator; When narrowing; Then reject before attempting anext."""
        accepted = isinstance(PolicyProvider(), ClosableSourceIterator)

        self.assertFalse(accepted)

    def test_preserves_iteration_contract_when_protocol_members_are_inspected(self) -> None:
        """Given a closable iterator port; When inspecting; Then retain typed async operations."""
        annotations = get_type_hints(ClosableSourceIterator.__aiter__)

        self.assertEqual(annotations, {"return": ClosableSourceIterator})
        self.assertFalse(iscoroutinefunction(ClosableSourceIterator.__aiter__))
        self.assertEqual(get_type_hints(ClosableSourceIterator.__anext__), {"return": SourceBatch})
        self.assertEqual(get_type_hints(ClosableSourceIterator.aclose), {"return": NoneType})
        self.assertTrue(iscoroutinefunction(ClosableSourceIterator.__anext__))
        self.assertTrue(iscoroutinefunction(ClosableSourceIterator.aclose))

    def test_accepts_provider_when_policy_is_structurally_available(self) -> None:
        """Given a policy-only capability; When narrowing; Then retain its explicit policy."""
        provider: StreamingPolicyProvider = PolicyProvider()

        accepted = isinstance(provider, StreamingPolicyProvider)

        self.assertTrue(accepted)
        self.assertEqual(provider.streaming_policy, StreamPolicy("checkpoint", 17))
        self.assertNotIsInstance(IteratorWithoutClose(), StreamingPolicyProvider)

    def test_exposes_only_safe_metadata_when_report_contract_is_inspected(self) -> None:
        """Given reporting ports; When inspecting types; Then expose fixed metadata and codes."""
        annotations = get_type_hints(StreamReport)

        self.assertEqual(annotations, {
            "source_id": str,
            "code": Literal["stream_ok", "stream_failed", "stream_ended", "frame_rejected",
                            "reconnect_scheduled", "backlog_soft", "backlog_hard",
                            "backlog_resumed", "gap_risk"],
            "reason": SourceErrorCode | Literal["disconnect", "backpressure", "shutdown"] | None,
            "backlog": int | None,
            "delay_seconds": float | None,
        })
        self.assertEqual(FrameRejectionReason.__value__, Literal["decode", "mapping", "limit"])
        self.assertEqual(get_type_hints(StreamReporter.emit),
                         {"report": StreamReport, "return": NoneType})
        self.assertFalse(iscoroutinefunction(StreamReporter.emit))

    def test_omits_optional_metadata_when_only_report_code_is_known(self) -> None:
        """Given only source and code; When reporting; Then keep unknown metadata absent."""
        report = StreamReport("feed", "stream_ok")

        self.assertEqual((report.reason, report.backlog, report.delay_seconds), (None, None, None))

    def test_rejects_assignment_when_report_is_frozen(self) -> None:
        """Given a safe report; When assigning a field; Then retain a frozen slotted value."""
        report = StreamReport("feed", "gap_risk", "disconnect")

        with self.assertRaises(FrozenInstanceError):
            setattr(report, fields(report)[0].name, "other")
        self.assertFalse(hasattr(report, "__dict__"))

    def test_emits_report_when_synchronous_reporter_is_called(self) -> None:
        """Given a structural reporter; When emitting; Then synchronously record exact metadata."""
        recorder = RecordingStreamReporter()
        reporter: StreamReporter = recorder
        report = StreamReport("feed", "reconnect_scheduled", "disconnect", 4, 1.5)

        assert_type(reporter.emit(report), None)

        self.assertEqual(recorder.reports, [report])


class StreamingIteratorUsageTests(IsolatedAsyncioTestCase):
    async def test_yields_batch_when_native_generator_satisfies_closable_protocol(self) -> None:
        """Given a native async generator; When consuming through the port; Then yield its batch."""
        expected = SourceBatch(events=(), has_checkpoint=True, checkpoint={"cursor": 7})

        async def batches() -> AsyncGenerator[SourceBatch, None]:
            yield expected

        iterator = batches()
        assert isinstance(iterator, ClosableSourceIterator)
        self.assertIs(aiter(iterator), iterator)

        batch = assert_type(await anext(iterator), SourceBatch)

        self.assertIs(batch, expected)
        await iterator.aclose()

    async def test_drains_generator_when_iterator_is_closed_after_a_batch(self) -> None:
        """Given a suspended generator; When closing through the port; Then run its finalizer."""
        finalized: list[str] = []

        async def batches() -> AsyncGenerator[SourceBatch, None]:
            try:
                yield SourceBatch(events=())
            finally:
                finalized.append("closed")

        iterator = batches()
        assert isinstance(iterator, ClosableSourceIterator)
        await anext(iterator)

        await iterator.aclose()

        self.assertEqual(finalized, ["closed"])
        with self.assertRaises(StopAsyncIteration):
            await anext(iterator)
