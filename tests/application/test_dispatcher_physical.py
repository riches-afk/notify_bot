import asyncio
import threading
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.application.delivery_binding import DeliveryBindings
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.models import DeliveryRequest, SendResult
from relay_engine.domain.repository import CandidateQuery, ClaimQuery, DeliveryCandidate
from tests.application.dispatcher_fixture import DispatchClient, DispatcherFixture, turn


class PhysicalClient(DispatchClient):
    def __init__(self, runner: ExecutorBlockingSendRunner) -> None:
        super().__init__()
        self.runner = runner
        self.release = threading.Event()
        self.physical_entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        self.physical_error: RuntimeError | None = None

    async def send(self, request: DeliveryRequest) -> SendResult:
        self.sent.append(request)
        self.entered.set()
        self.active += 1
        try:
            return await self.runner.run(self._operation)
        finally:
            self.active -= 1

    def _operation(self) -> SendResult:
        self.loop.call_soon_threadsafe(self.physical_entered.set)
        if not self.release.wait(10):
            raise TimeoutError("test physical barrier timed out")
        if self.physical_error is not None:
            raise self.physical_error
        return SendResult(remote_message_id="physical-success")


class DispatcherPhysicalTests(DispatcherFixture):
    async def physical_resources(
        self, settings: DispatchSettings | None = None,
    ) -> tuple[DeliveryRepository, ClientRuntime, PhysicalClient]:
        await self.seed()
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1_000_000_000} "
                 "WHERE target_id='second'")
        repository, runtime = await self.resources(settings)
        runner = ExecutorBlockingSendRunner(runtime.settings.global_concurrency)
        self.stack.push_async_callback(runner.aclose)
        client = PhysicalClient(runner)
        self.addCleanup(client.release.set)
        self.stack.push_async_callback(client.aclose)
        clients = {**runtime.clients, "alpha": client}
        runtime = replace(runtime, clients=clients,
            bindings=DeliveryBindings(self.config, clients, self.registry))
        return repository, runtime, client

    def observe_cancellation(self, client: PhysicalClient) -> None:
        future = next(iter(client.runner._active))
        original = future.cancel

        def cancel() -> bool:
            client.cancel_requested.set()
            return original()

        self.stack.enter_context(patch.object(future, "cancel", cancel))

    async def test_records_unknown_after_drain_when_timeout_has_a_late_success(self) -> None:
        """Given blocked physical work; When the deadline expires; Then drain before unknown."""
        repository, runtime, client = await self.physical_resources()
        dispatcher = self.dispatcher(repository, runtime)
        deadlines: list[asyncio.Timeout] = []
        original_timeout = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            deadline = original_timeout(seconds)
            deadlines.append(deadline)
            return deadline

        with patch("relay_engine.application.delivery_jobs.asyncio.timeout", timeout):
            running = asyncio.create_task(dispatcher.run_once(1))
            try:
                await asyncio.wait_for(client.physical_entered.wait(), 5)
                self.observe_cancellation(client)
                deadlines[0].reschedule(asyncio.get_running_loop().time())

                await asyncio.wait_for(client.cancel_requested.wait(), 5)

                self.assertFalse(running.done())
                self.assertEqual(client.active, 1)
                self.assertEqual(len(dispatcher._admission.active_ids), 1)
                self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "started")
            finally:
                client.release.set()
            self.assertEqual(await asyncio.wait_for(running, 5), 1)
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "unknown")
        self.assertEqual(self.scalar("SELECT error_code FROM delivery_attempts"), "send_timeout")
        self.assertEqual(self.scalar("SELECT remote_message_id FROM deliveries "
                                     "WHERE target_id='first'"), None)
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_leaves_sending_when_external_cancellation_drains_a_late_defect(self) -> None:
        """Given a physical send; When cancelled repeatedly; Then drain without accounting."""
        repository, runtime, client = await self.physical_resources()
        dispatcher = self.dispatcher(repository, runtime)
        client.physical_error = RuntimeError("late physical defect")
        diagnostics: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def diagnose(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
            diagnostics.append(str(context.get("message")))

        loop.set_exception_handler(diagnose)
        running = asyncio.create_task(dispatcher.run_once(1))
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            self.observe_cancellation(client)
            running.cancel()
            await asyncio.wait_for(client.cancel_requested.wait(), 5)
            for _ in range(3):
                running.cancel()
                await turn()
                self.assertFalse(running.done())
                self.assertEqual(len(dispatcher._admission.active_ids), 1)
        finally:
            client.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)
            loop.set_exception_handler(previous)
        await turn()
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts"), "started")
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "sending")
        self.assertEqual(diagnostics, [])
        self.assertEqual(client.runner._active, {})
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_rejects_stale_success_when_an_external_owner_takes_over(self) -> None:
        """Given an in-process tail; When external recovery takes ownership; Then old CAS loses."""
        repository, runtime, client = await self.physical_resources()
        dispatcher = self.dispatcher(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            self.now += 120_000
            await repository.recover_expired_claims(self.now)
            self.now += 2000
            candidate = (await repository.list_due_candidates(CandidateQuery(self.now, 1)))[0]
            replacement = (await repository.claim_due(ClaimQuery(
                self.now, 120_000, 1, (candidate.request.delivery_id,),
            )))[0]
        finally:
            client.release.set()
        self.assertEqual(await asyncio.wait_for(running, 5), 1)

        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts "
                                     "WHERE outcome='success'"), 0)
        self.assertEqual(self.scalar("SELECT claim_token FROM deliveries WHERE target_id='first'"),
                         replacement.claim_token)
        self.assertTrue(await repository.finish_success(replacement, SendResult()))

    async def test_filters_active_identity_when_external_recovery_makes_its_row_due(self) -> None:
        """Given an active tail; When external recovery retries it; Then scans cannot resend."""
        repository, runtime, client = await self.physical_resources(DispatchSettings(
            scan_interval_seconds=0.005,
        ))
        dispatcher = self.dispatcher(repository, runtime)
        checked = asyncio.Event()
        original = repository.list_due_candidates
        identity = ""

        async def candidates(query: CandidateQuery) -> tuple[DeliveryCandidate, ...]:
            found = await original(query)
            if self.now >= 1_800_000_122_000 and identity in query.excluded_delivery_ids:
                self.assertFalse(any(item.request.delivery_id == identity for item in found))
                checked.set()
            return found

        with patch.object(repository, "list_due_candidates", candidates):
            running = asyncio.create_task(dispatcher.run())
            try:
                await asyncio.wait_for(client.physical_entered.wait(), 5)
                identity = client.sent[0].delivery_id
                self.now += 120_000
                self.assertEqual(await repository.recover_expired_claims(self.now), 1)
                self.now += 2000

                await asyncio.wait_for(checked.wait(), 5)

                self.assertEqual(len(client.sent), 1)
                self.assertEqual(self.scalar("SELECT attempts FROM deliveries "
                                             "WHERE target_id='first'"), 1)
            finally:
                dispatcher.stop()
                client.release.set()
                await asyncio.wait_for(running, 5)

    async def test_grace_drains_when_close_is_repeatedly_cancelled(self) -> None:
        """Given a blocked worker past grace; When close is cancelled; Then retain resources."""
        repository, runtime, client = await self.physical_resources(DispatchSettings(
            shutdown_grace_seconds=0.001,
        ))
        dispatcher = self.dispatcher(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))
        closing: asyncio.Task[None] | None = None
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            self.observe_cancellation(client)
            closing = asyncio.create_task(dispatcher.aclose())
            await asyncio.wait_for(client.cancel_requested.wait(), 5)
            for _ in range(3):
                closing.cancel()
                await turn()
                self.assertFalse(closing.done())
                self.assertFalse(client.closed)
            self.assertIsNotNone(await repository.read_snapshot_for_delivery(
                self.snapshot.config_hash,
            ))
        finally:
            client.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)
            if closing is not None:
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(closing, 5)
        self.assertEqual(dispatcher._jobs.tasks, ())
        self.assertEqual(dispatcher._admission.active_ids, ())
