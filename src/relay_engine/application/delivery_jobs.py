import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic as monotonic_clock
from typing import assert_never

from relay_engine.application.delivery_admission import DeliveryAdmission
from relay_engine.application.delivery_cleanup import drain
from relay_engine.application.delivery_diagnostics import DeliveryDiagnostics
from relay_engine.contracts.client import Client
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.diagnostics import DiagnosticOutcome
from relay_engine.domain.errors import SendError
from relay_engine.domain.repository import DeliveryCandidate, DeliveryClaim


@dataclass(slots=True)
class SendJob:
    claim: DeliveryClaim
    client: Client
    entered: bool = False

    @property
    def candidate(self) -> DeliveryCandidate:
        return DeliveryCandidate(self.claim.request, self.claim.client_id, self.claim.config_hash)


class DeliveryJobs:
    def __init__(
        self, repository: DeliveryRepository, admission: DeliveryAdmission, wake: asyncio.Event,
        *, diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = monotonic_clock,
    ) -> None:
        self._diagnostics = DeliveryDiagnostics(repository, diagnostics, monotonic)
        self._admission = admission
        self._wake = wake
        self._jobs: dict[asyncio.Task[None], SendJob] = {}

    @property
    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        return tuple(self._jobs)

    def start(self, claim: DeliveryClaim, client: Client) -> None:
        job = SendJob(claim, client)
        task = asyncio.create_task(self._send(job))
        self._jobs[task] = job
        task.add_done_callback(self._completed)

    def _completed(self, task: asyncio.Task[None]) -> None:
        self._wake.set()

    def check(self) -> None:
        for task in self._jobs:
            if task.done():
                task.result()

    async def reap(self) -> None:
        finished = tuple(task for task in self._jobs if task.done())
        for task in finished:
            entered = self._jobs[task].entered
            await self._retire(task)
            if entered or not task.cancelled():
                task.result()

    def cancel_unstarted(self) -> None:
        for task, job in self._jobs.items():
            if not job.entered:
                task.cancel()

    def cancel(self) -> None:
        for task in self._jobs:
            if not task.done():
                task.cancel()

    async def settle(self) -> None:
        await asyncio.gather(*self.tasks, return_exceptions=True)
        retiring = tuple(self._retire(task) for task in self.tasks)
        results = await asyncio.gather(*retiring, return_exceptions=True)
        for result in results:
            if result is not None:
                raise result

    async def _retire(self, task: asyncio.Task[None]) -> None:
        job = self._jobs[task]
        if not task.cancelled():
            task.exception()
        try:
            if not job.entered:
                await drain(self._diagnostics.release(job.claim))
        finally:
            self._admission.release(job.candidate)
            self._diagnostics.emit("admission", "succeeded", job.claim,
                                   reason="response", item_count=0)
            del self._jobs[task]

    async def _send(self, job: SendJob) -> None:
        deadline = asyncio.timeout(job.client.execution_policy.timeout_seconds)
        started = None
        handled = False
        try:
            async with deadline:
                self._admission.consume(job.candidate)
                job.entered = True
                started = self._diagnostics.start()
                self._diagnostics.emit("send", "started", job.claim, reason="request")
                result = await job.client.send(job.claim.request)
        except SendError as error:
            handled = True
            failure = SendError("unknown", code="send_timeout") if deadline.expired() else error
        except TimeoutError:
            if not deadline.expired():
                raise
            handled = True
            failure = SendError("unknown", code="send_timeout")
        except asyncio.CancelledError:
            handled = True
            self._diagnostics.emit("send", "cancelled", job.claim,
                                   reason="shutdown", started=started)
            raise
        else:
            handled = True
            if not deadline.expired():
                self._diagnostics.emit("send", "succeeded", job.claim,
                                       reason="response", started=started)
                await self._diagnostics.success(job.claim, result)
                return
            failure = SendError("unknown", code="send_timeout")
        finally:
            if not handled and job.entered:
                self._diagnostics.emit("send", "failed", job.claim,
                                       reason="fatal", started=started)
        outcome: DiagnosticOutcome
        match failure.category:
            case "unknown":
                outcome = "unknown"
            case "transient" | "rate_limited" | "permanent":
                outcome = "failed"
            case unreachable:
                assert_never(unreachable)
        self._diagnostics.emit("send", outcome, job.claim, started=started,
                               reason=("timeout" if failure.code == "send_timeout"
                                       else "destination"))
        await self._diagnostics.failure(job.claim, failure)
