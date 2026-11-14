import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from time import monotonic as monotonic_clock
from time import time_ns
from typing import assert_never

from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.application.delivery_admission import DeliveryAdmission
from relay_engine.application.delivery_cleanup import drain
from relay_engine.application.delivery_diagnostics import DeliveryDiagnostics
from relay_engine.application.delivery_jobs import DeliveryJobs
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.repository import CandidateQuery, ClaimQuery, DeliveryCandidate


def now_ms() -> int:
    return time_ns() // 1_000_000


class DeliveryDispatcher:
    def __init__(
        self, repository: DeliveryRepository, runtime: ClientRuntime,
        *, clock: Callable[[], int] = now_ms, monotonic: Callable[[], float] = monotonic_clock,
        diagnostics: DiagnosticObserver | None = None,
    ) -> None:
        self._repository = repository
        self._runtime = runtime
        self._clock = clock
        self._wake = asyncio.Event()
        self._admission = DeliveryAdmission(runtime, monotonic)
        self._diagnostics = DeliveryDiagnostics(repository, diagnostics, monotonic)
        self._jobs = DeliveryJobs(repository, self._admission, self._wake,
                                  diagnostics=diagnostics, monotonic=monotonic)
        self._stopped = False
        self._owner: asyncio.Task[int | None] | None = None
        self._finished = asyncio.Event()
        self._finished.set()

    async def run_once(self, limit: int = 50) -> int:
        """Return claims obtained, draining their outcomes; examine at most limit candidates."""
        self._enter()
        completed = False
        try:
            CandidateQuery(self._clock(), limit)
            claimed = examined = 0
            rejected: set[str] = set()
            while not self._stopped and examined < limit:
                visited, obtained = await self._scan(limit - examined, rejected)
                examined += visited
                claimed += obtained
                if not self._jobs.tasks:
                    break
                await asyncio.wait(self._jobs.tasks, return_when=asyncio.FIRST_COMPLETED)
                await self._jobs.reap()
            await self._join()
            completed = True
            return claimed
        finally:
            await self._leave(completed)

    async def run(
        self, *, wait: Callable[[asyncio.Event], Awaitable[None]] | None = None,
    ) -> None:
        """Own this task explicitly; scans remain periodic while bounded send jobs are active.

        An injected wait must wake on the supplied event, including stop().
        """
        self._enter()
        completed = False
        try:
            while not self._stopped:
                self._wake.clear()
                examined, _ = await self._scan(50)
                if examined == 50 and self._admission.available:
                    self.notify()
                if not self._stopped:
                    await (self._wait() if wait is None else wait(self._wake))
            await self._join()
            completed = True
        finally:
            await self._leave(completed)

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._jobs.cancel_unstarted()
        self.notify()

    async def aclose(self) -> None:
        """Stop, allow the grace interval, then cancel and drain before storage may close."""
        self.stop()
        await drain(self._close())

    async def _close(self) -> None:
        deadline = asyncio.timeout(self._runtime.settings.shutdown_grace_seconds)
        try:
            async with deadline:
                await self._finished.wait()
        except TimeoutError:
            if not deadline.expired():
                raise
            self._jobs.cancel()
            if self._owner is not None:
                self._owner.cancel()
            await self._finished.wait()

    def _enter(self) -> None:
        if self._owner is not None:
            raise ValueConstraintError("delivery dispatcher already has an active invocation")
        self._owner = asyncio.current_task()
        self._finished.clear()

    async def _leave(self, completed: bool) -> None:
        if not completed:
            self.stop()
            self._jobs.cancel()
        try:
            await drain(self._jobs.settle())
        finally:
            self._owner = None
            self._finished.set()

    async def _join(self) -> None:
        while self._jobs.tasks:
            await asyncio.wait(self._jobs.tasks, return_when=asyncio.FIRST_COMPLETED)
            await self._jobs.reap()

    async def _wait(self) -> None:
        deadline = asyncio.timeout(self._runtime.settings.scan_interval_seconds)
        try:
            async with deadline:
                await self._wake.wait()
        except TimeoutError:
            if not deadline.expired():
                raise

    async def _scan(
        self, budget: int, rejected_targets: set[str] | None = None,
    ) -> tuple[int, int]:
        await self._jobs.reap()
        if self._stopped:
            return 0, 0
        await self._diagnostics.recover(self._clock(), self._admission.active_ids)
        rejected = set() if rejected_targets is None else rejected_targets
        seen: set[str] = set()
        examined = claimed = 0
        while not self._stopped and examined < budget:
            await self._jobs.reap()
            if not self._admission.available:
                break
            query = self._admission.query(self._clock(), rejected)
            query = replace(query, excluded_delivery_ids=tuple(sorted(
                set(query.excluded_delivery_ids) | seen,
            )))
            candidates = await self._repository.list_due_candidates(query)
            if not candidates or self._stopped:
                break
            candidate = candidates[0]
            seen.add(candidate.request.delivery_id)
            examined += 1
            obtained, incompatible = await self._admit(candidate)
            claimed += obtained
            if incompatible:
                rejected.add(candidate.request.target_id)
        return examined, claimed

    async def _admit(self, candidate: DeliveryCandidate) -> tuple[int, bool]:
        self._admission.reserve(candidate)
        self._diagnostics.emit("admission", "succeeded", candidate, reason="request", item_count=1)
        claim = None
        transferred = False
        try:
            snapshot = await self._repository.read_snapshot_for_delivery(candidate.config_hash)
            try:
                client = await self._runtime.bindings.validate_candidate(candidate, snapshot)
            except SendError as error:
                match error.category:
                    case "permanent":
                        await self._diagnostics.reject(candidate, error)
                        return 0, True
                    case "transient" | "rate_limited" | "unknown":
                        raise
                    case unreachable:
                        assert_never(unreachable)
            self._jobs.check()
            if self._stopped:
                return 0, False
            claims = await self._diagnostics.claim(ClaimQuery(
                self._clock(), self._runtime.settings.lease_seconds * 1000, 1,
                (candidate.request.delivery_id,),
            ), candidate)
            if not claims:
                return 0, False
            claim = claims[0]
            self._jobs.check()
            if not self._stopped:
                self._jobs.start(claim, client)
                transferred = True
            return 1, False
        finally:
            if not transferred:
                try:
                    if claim is not None:
                        await drain(self._diagnostics.release(claim))
                finally:
                    self._admission.release(candidate)
                    self._diagnostics.emit("admission", "succeeded", candidate,
                                           reason="response", item_count=0)
