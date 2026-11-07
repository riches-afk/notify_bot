from collections.abc import Callable

from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.domain.delivery import TargetDispatchLimit
from relay_engine.domain.repository import CandidateQuery, DeliveryCandidate


class DeliveryAdmission:
    def __init__(self, runtime: ClientRuntime, monotonic: Callable[[], float]) -> None:
        self._runtime = runtime
        self._monotonic = monotonic
        self._reserved: dict[str, DeliveryCandidate] = {}
        self._clients: dict[str, int] = {}
        self._targets: dict[str, int] = {}
        self._client_due: dict[str, float] = {}
        self._target_due: dict[str, float] = {}
        self._client_holds: set[str] = set()
        self._target_holds: set[str] = set()
        self._pending: set[str] = set()

    @property
    def available(self) -> bool:
        return len(self._reserved) < self._runtime.settings.global_concurrency

    @property
    def active_ids(self) -> tuple[str, ...]:
        return tuple(self._reserved)

    def query(self, now_ms: int, rejected_targets: set[str]) -> CandidateQuery:
        now = self._monotonic()
        clients = tuple(identifier for identifier, client in self._runtime.clients.items() if (
            self._clients.get(identifier, 0) >= client.execution_policy.max_concurrency
            or identifier in self._client_holds
            or self._client_due.get(identifier, now) > now
        ))
        target_ids = self._targets.keys() | self._target_due.keys() | self._target_holds
        targets = rejected_targets | {identifier for identifier in target_ids if (
            self._targets.get(identifier, 0) >= self._limit(identifier).max_concurrency
            or identifier in self._target_holds
            or self._target_due.get(identifier, now) > now
        )}
        return CandidateQuery(now_ms, 1, clients, tuple(sorted(targets)), self.active_ids)

    def reserve(self, candidate: DeliveryCandidate) -> None:
        client_id, target_id = candidate.client_id, candidate.request.target_id
        self._reserved[candidate.request.delivery_id] = candidate
        self._pending.add(candidate.request.delivery_id)
        self._clients[client_id] = self._clients.get(client_id, 0) + 1
        self._targets[target_id] = self._targets.get(target_id, 0) + 1
        if client_id in self._runtime.settings.client_rate_limits:
            self._client_holds.add(client_id)
        if self._limit(target_id).rate_per_second is not None:
            self._target_holds.add(target_id)

    def consume(self, candidate: DeliveryCandidate) -> None:
        now = self._monotonic()
        self._pending.remove(candidate.request.delivery_id)
        client_id, target_id = candidate.client_id, candidate.request.target_id
        client_rate = self._runtime.settings.client_rate_limits.get(client_id)
        target_rate = self._limit(target_id).rate_per_second
        if client_rate is not None:
            self._client_due[client_id] = now + 1 / client_rate
            self._client_holds.discard(client_id)
        if target_rate is not None:
            self._target_due[target_id] = now + 1 / target_rate
            self._target_holds.discard(target_id)

    def release(self, candidate: DeliveryCandidate) -> None:
        del self._reserved[candidate.request.delivery_id]
        for counts, identifier in ((self._clients, candidate.client_id),
                                   (self._targets, candidate.request.target_id)):
            counts[identifier] -= 1
            if not counts[identifier]:
                del counts[identifier]
        if candidate.request.delivery_id in self._pending:
            self._pending.remove(candidate.request.delivery_id)
            self._client_holds.discard(candidate.client_id)
            self._target_holds.discard(candidate.request.target_id)

    def _limit(self, identifier: str) -> TargetDispatchLimit:
        return self._runtime.settings.target_limits.get(identifier, TargetDispatchLimit())
