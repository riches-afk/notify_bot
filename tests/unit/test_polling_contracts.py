from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, fields, replace
from inspect import iscoroutinefunction, signature
from types import NoneType
from typing import Literal, assert_type, get_type_hints
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.contracts.polling import (
    PollingReport,
    PollingReporter,
    PollingRepository,
    PollingStorage,
)
from relay_engine.contracts.repository import DeliveryRepository, InboxRepository
from relay_engine.contracts.scheduler import PollingScheduler, PollJob, PollOperation
from relay_engine.contracts.source import PollingSource, Source
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import (
    PollBinding,
    SchedulerError,
    SchedulerErrorCode,
    SourceError,
    SourceErrorCode,
)
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail


class CheckpointSource:
    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        return SourceBatch(events=(), has_checkpoint=True, checkpoint=checkpoint)

    async def aclose(self) -> None:
        return None


class RecordingReporter:
    def __init__(self) -> None:
        self.reports: list[PollingReport] = []

    def emit(self, report: PollingReport) -> None:
        self.reports.append(report)


class PollingValueTests(TestCase):
    def test_uses_bounded_defaults_when_execution_settings_are_created(self) -> None:
        """Given bound HTTP fields; When constructing settings; Then retain bounded defaults."""
        settings = HttpExecutionSettings("https://example.test/feed", "body", "text")

        self.assertEqual((settings.timeout_seconds, settings.max_event_bytes,
                          settings.max_batch_events, settings.max_decoded_response_bytes),
                         (15, 262144, 100, 33554432))
        self.assertEqual((settings.literal_headers, settings.secret_headers,
                          settings.query_params), ((), (), ()))
        self.assertEqual((settings.items_path, settings.external_id_path,
                          settings.occurred_at_path, settings.cursor_query_param,
                          settings.next_checkpoint_path), (None, None, None, None, None))

    def test_retains_bound_values_when_execution_limits_are_lowered(self) -> None:
        """Given already bound fields; When composing settings; Then retain tuples and mappings."""
        settings = HttpExecutionSettings(
            "http://127.0.0.1/feed", "body", "json",
            literal_headers=(("Accept", "application/json"),),
            secret_headers=(("Authorization", "FEED_AUTH"),), query_params=(("page", "1"),),
            items_path="items", external_id_path="id", occurred_at_path="timestamp",
            cursor_query_param="cursor", next_checkpoint_path="next", timeout_seconds=0.5,
            max_event_bytes=1, max_batch_events=1, max_decoded_response_bytes=1,
        )

        self.assertEqual((settings.url, settings.content_path, settings.content_kind),
                         ("http://127.0.0.1/feed", "body", "json"))
        self.assertEqual((settings.literal_headers, settings.secret_headers, settings.query_params),
                         ((("Accept", "application/json"),), (("Authorization", "FEED_AUTH"),),
                          (("page", "1"),)))
        self.assertEqual((settings.items_path, settings.external_id_path, settings.occurred_at_path,
                          settings.cursor_query_param, settings.next_checkpoint_path),
                         ("items", "id", "timestamp", "cursor", "next"))

    def test_rejects_timeout_when_execution_or_binding_deadline_is_unusable(self) -> None:
        """Given nonpositive or nonfinite timeouts; When constructing values; Then reject them."""
        settings = HttpExecutionSettings("https://example.test", "body", "text")
        binding = PollBinding("feed", "a" * 64, ExternalIdDedup())

        for timeout in (0, -1, float("nan"), float("inf"), -float("inf")):
            for value in (settings, binding):
                with (self.subTest(value=type(value).__name__, timeout=timeout),
                      self.assertRaises(ValueConstraintError)):
                    replace(value, timeout_seconds=timeout)

    def test_rejects_limits_when_outside_supported_positive_integer_bounds(self) -> None:
        """Given unsupported execution limits; When replacing settings; Then reject each bound."""
        settings = HttpExecutionSettings("https://example.test", "body", "text")

        overrides: tuple[tuple[int, Callable[[int], HttpExecutionSettings]], ...] = (
            (262144, lambda value: replace(settings, max_event_bytes=value)),
            (100, lambda value: replace(settings, max_batch_events=value)),
            (33554432, lambda value: replace(settings, max_decoded_response_bytes=value)),
        )
        for maximum, create in overrides:
            for limit in (0, -1, True, maximum + 1):
                with (self.subTest(maximum=maximum, limit=limit),
                      self.assertRaises(ValueConstraintError)):
                    create(limit)

    def test_rejects_cursor_when_only_one_cursor_field_is_provided(self) -> None:
        """Given an incomplete cursor pair; When constructing settings; Then reject it."""
        settings = HttpExecutionSettings("https://example.test", "body", "text")

        for cursor, checkpoint in (("cursor", None), (None, "next")):
            with (self.subTest(cursor=cursor, checkpoint=checkpoint),
                  self.assertRaises(ValueConstraintError)):
                replace(settings, cursor_query_param=cursor, next_checkpoint_path=checkpoint)

    def test_preserves_policy_when_poll_binding_is_composed(self) -> None:
        """Given either dedup policy; When binding a source; Then preserve the exact policy."""
        policies: tuple[DedupPolicy, ...] = (ExternalIdDedup(), ContentWindowDedup(30))

        for policy in policies:
            binding = PollBinding("feed", "a" * 64, policy)

            self.assertIs(binding.dedup_policy, policy)
            self.assertEqual((binding.source_id, binding.config_hash, binding.timeout_seconds),
                             ("feed", "a" * 64, 15))

    def test_rejects_interval_when_job_cannot_be_scheduled(self) -> None:
        """Given unusable intervals; When constructing jobs; Then reject before scheduling."""
        async def operation() -> None:
            return None

        for interval in (0, -1, True):
            with self.subTest(interval=interval), self.assertRaises(ValueConstraintError):
                PollJob("feed", interval, operation)

    def test_rejects_mutation_when_polling_values_are_composed(self) -> None:
        """Given composed values; When assigning fields; Then preserve frozen slotted values."""
        async def operation() -> None:
            return None

        values = (HttpExecutionSettings("https://example.test", "body", "text"),
                  PollBinding("feed", "a" * 64, ExternalIdDedup()),
                  PollingReport(None, "backlog_soft", backlog=0), PollJob("feed", 1, operation))
        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))
        self.assertTrue(vars(PollingStorage)["__dataclass_params__"].frozen)
        self.assertNotIn("__dict__", PollingStorage.__slots__)


class PollingErrorTests(TestCase):
    def test_exposes_only_fixed_code_when_error_args_or_cause_contain_secrets(self) -> None:
        """Given private args and causes; When formatting typed errors; Then expose only codes."""
        source_codes: tuple[SourceErrorCode, ...] = (
            "request", "response", "decode", "mapping", "checkpoint", "limit",
        )
        scheduler_codes: tuple[SchedulerErrorCode, ...] = ("job", "shutdown", "callback")
        errors = tuple(SourceError(code) for code in source_codes) + tuple(
            SchedulerError(code) for code in scheduler_codes
        )
        for error in errors:
            error.args = ("private upstream credentials",)
            error.__cause__ = ValueError("private response")

            self.assertEqual(str(error), error.code)

    def test_preserves_exception_when_contextlib_restores_traceback(self) -> None:
        """Given mutable typed errors; When leaving a context manager; Then preserve identity."""
        @contextmanager
        def managed() -> Iterator[None]:
            yield

        for error in (SourceError("request"), SchedulerError("shutdown")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)) as raised, managed():
                    raise error

                self.assertIs(raised.exception, error)


class PollingContractTests(TestCase):
    def test_extends_only_polling_port_when_backlog_contract_is_inspected(self) -> None:
        """Given separate inbox ports; When inspecting polling; Then add async backlog count."""
        self.assertIn(InboxRepository, PollingRepository.__mro__)
        self.assertTrue(iscoroutinefunction(PollingRepository.count_backlog))
        self.assertEqual(get_type_hints(PollingRepository.count_backlog), {"return": int})
        self.assertFalse(hasattr(InboxRepository, "count_backlog"))
        self.assertEqual(get_type_hints(PollingStorage), {
            "inbox": PollingRepository[DedupPolicy], "deliveries": DeliveryRepository,
        })

    def test_retains_sync_reporter_when_report_contract_is_inspected(self) -> None:
        """Given safe reporting ports; When inspecting types; Then expose only fixed metadata."""
        self.assertFalse(iscoroutinefunction(PollingReporter.emit))
        self.assertEqual(get_type_hints(PollingReporter.emit),
                         {"report": PollingReport, "return": NoneType})
        self.assertEqual(get_type_hints(PollingReport), {
            "source_id": str | None,
            "code": Literal["poll_ok", "poll_failed", "fetch_timeout", "backlog_soft",
                            "backlog_hard", "backlog_resumed", "scheduler_failed",
                            "parent_parse_fallback", "summary_shortening_fallback"],
            "reason": SourceErrorCode | None, "backlog": int | None,
            "parent_ordinal": int | None,
            "detail": SummaryShorteningDetail | None,
        })

    def test_retains_lifecycle_shapes_when_scheduler_contract_is_inspected(self) -> None:
        """Given scheduler ports; When inspecting lifecycle; Then keep sync controls/async acks."""
        for method in (PollingScheduler.start, PollingScheduler.pause):
            self.assertFalse(iscoroutinefunction(method))
            self.assertEqual(get_type_hints(method), {"return": NoneType})
        for async_method in (PollingScheduler.wait_failure, PollingScheduler.aclose):
            self.assertTrue(iscoroutinefunction(async_method))
            self.assertEqual(get_type_hints(async_method), {"return": NoneType})
        self.assertFalse(iscoroutinefunction(PollingScheduler.add))
        self.assertEqual(get_type_hints(PollingScheduler.add), {"job": PollJob, "return": NoneType})
        self.assertEqual(tuple(signature(PollingScheduler.add).parameters), ("self", "job"))
        self.assertEqual(get_type_hints(PollJob),
                         {"source_id": str, "interval_seconds": int, "operation": PollOperation})
        self.assertEqual(get_type_hints(PollingSource.fetch),
                         {"checkpoint": JsonValue, "return": SourceBatch})
        self.assertEqual(get_type_hints(Source.aclose), {"return": NoneType})


class PollingUsageTests(IsolatedAsyncioTestCase):
    async def test_fetches_checkpoint_when_structural_source_is_consumed(self) -> None:
        """Given a structural source; When fetching; Then preserve its checkpoint."""
        source: PollingSource = CheckpointSource()
        self.assertIsInstance(source, PollingSource)
        self.assertNotIsInstance(RecordingReporter(), PollingSource)

        batch = await source.fetch({"cursor": 7})

        self.assertEqual(batch, SourceBatch(
            events=(), has_checkpoint=True, checkpoint={"cursor": 7},
        ))
        await source.aclose()

    async def test_emits_report_when_job_operation_is_awaited(self) -> None:
        """Given a job and sync reporter; When awaiting the operation; Then emit its report."""
        recorder = RecordingReporter()
        reporter: PollingReporter = recorder
        report = PollingReport("feed", "poll_ok")

        async def operation() -> None:
            assert_type(reporter.emit(report), None)

        job = PollJob("feed", 30, operation)
        pending = assert_type(job.operation(), Coroutine[None, None, None])

        await pending

        self.assertEqual(recorder.reports, [report])
