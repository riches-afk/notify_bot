import ast
import asyncio
import logging
from datetime import UTC, datetime
from inspect import getfile, iscoroutinefunction, signature
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from relay_engine.contracts.scheduler import PollJob
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SchedulerError
from relay_engine.infrastructure import polling_scheduler, scheduler_api
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.infrastructure.scheduler_api import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    EVENT_SCHEDULER_SHUTDOWN,
    AsyncIOExecutor,
    AsyncIOScheduler,
    JobExecutionEvent,
    JobSubmissionEvent,
    MemoryJobStore,
    SchedulerEvent,
)
from tests.infrastructure.scheduler_fixture import RecordingScheduler


class PollingSchedulerPrivacyTests(IsolatedAsyncioTestCase):
    async def test_signals_safe_job_error_when_operation_contains_private_exception(self) -> None:
        """Given a secret-bearing error; When the job fails; Then signal only a fixed safe code."""
        sdk = RecordingScheduler()
        with patch(
            "relay_engine.infrastructure.polling_scheduler.AsyncIOScheduler", return_value=sdk,
        ):
            scheduler = ApsPollingScheduler()
        self.addAsyncCleanup(scheduler.aclose)

        async def operation() -> None:
            raise RuntimeError("payload=synthetic-private https://secret.invalid/token")

        scheduler.add(PollJob("alpha", 60, operation))
        logger = logging.getLogger("apscheduler.executors.default")
        filters, level = list(logger.filters), logger.level

        with self.assertLogs(level="DEBUG") as logs:
            scheduler.start()
            sdk.fire()
            with self.assertRaises(SchedulerError) as raised:
                await asyncio.wait_for(scheduler.wait_failure(), 5)
            logging.getLogger("application.marker").warning("application-outside")
            logger.warning("sdk-outside")
            await scheduler.aclose()

        self.assertEqual(raised.exception.code, "job")
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        rendered = "\n".join(logs.output)
        self.assertNotIn("synthetic-private", rendered)
        self.assertNotIn("secret.invalid", rendered)
        self.assertIn("application-outside", rendered)
        self.assertIn("sdk-outside", rendered)
        self.assertEqual((logger.filters, logger.level), (filters, level))

    async def test_rejects_unsafe_source_id_when_job_metadata_would_expose_it(self) -> None:
        """Given URL-like source metadata; When adding; Then reject with no source text."""
        scheduler = ApsPollingScheduler()
        self.addAsyncCleanup(scheduler.aclose)

        async def operation() -> None:
            return None

        with self.assertRaises(ValueConstraintError) as raised:
            scheduler.add(PollJob("https://private.invalid/token\nsecret", 60, operation))

        self.assertNotIn("private", str(raised.exception))


class PollingSchedulerPublicApiTests(TestCase):
    def test_matches_runtime_when_narrow_sdk_bridge_is_used(self) -> None:
        """Given the audited bridge; When inspecting runtime exports; Then signatures are honest."""
        self.assertFalse(iscoroutinefunction(AsyncIOScheduler.shutdown))
        for method, expected in (
            (AsyncIOScheduler.start, {"paused"}),
            (AsyncIOScheduler.shutdown, {"wait"}),
            (AsyncIOScheduler.add_listener, {"callback", "mask"}),
            (AsyncIOScheduler.remove_listener, {"callback"}),
            (AsyncIOScheduler.add_job, {"func", "trigger", "id", "name", "max_instances",
                                       "coalesce", "misfire_grace_time"}),
        ):
            with self.subTest(method=method.__name__):
                self.assertTrue(expected.issubset(signature(method).parameters))
        self.assertIs(scheduler_api.AsyncIOScheduler, AsyncIOScheduler)
        scheduler = AsyncIOScheduler(
            jobstores={"default": MemoryJobStore()},
            executors={"default": AsyncIOExecutor()}, timezone=UTC,
        )
        self.assertFalse(scheduler.running)
        event = SchedulerEvent(EVENT_SCHEDULER_SHUTDOWN)
        self.assertEqual(event.code, EVENT_SCHEDULER_SHUTDOWN)
        execution = JobExecutionEvent(EVENT_JOB_ERROR, "alpha", "default", datetime.now(UTC))
        submission = JobSubmissionEvent(
            EVENT_JOB_SUBMITTED, "alpha", "default", [datetime.now(UTC)],
        )
        self.assertEqual((execution.job_id, execution.exception, execution.traceback),
                         ("alpha", None, None))
        self.assertEqual(len(submission.scheduled_run_times), 1)
        constants = [EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MAX_INSTANCES,
                     EVENT_JOB_MISSED, EVENT_JOB_SUBMITTED, EVENT_SCHEDULER_SHUTDOWN]
        self.assertEqual(len(set(constants)), len(constants))
        self.assertTrue(all(value > 0 and value & (value - 1) == 0 for value in constants))

    def test_uses_public_sdk_only_when_adapter_is_inspected(self) -> None:
        """Given the adapter syntax; When inspecting attribute access; Then avoid SDK internals."""
        tree = ast.parse(Path(getfile(polling_scheduler)).read_text())
        forbidden = {"_pending_futures", "_eventloop", "_timeout", "_listeners",
                     "_process_jobs", "_dispatch_event", "_shutdown", "_queue"}

        accesses = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}

        self.assertEqual(accesses & forbidden, set())
