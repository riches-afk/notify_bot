from pathlib import Path

from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingRepository
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import DeliveryIntent, InboundMessage, JsonValue
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.domain.runtime_status import RepositoryOutcome


class ObservedPollingRepository[P]:
    def __init__(self, inner: PollingRepository[P], observer: OutcomeObserver) -> None:
        self._inner = inner
        self._observer = observer

    async def get_checkpoint(self, source_id: str) -> JsonValue:
        return await self._inner.get_checkpoint(source_id)

    async def commit_batch(self, commit: BatchCommit[P]) -> int:
        inserted = await self._inner.commit_batch(commit)
        self._observer.emit(RepositoryOutcome(
            "commit_batch", inserted, source_id=commit.source_id, offered=len(commit.batch.events),
        ))
        return inserted

    async def list_due_events(self, now_ms: int, limit: int) -> tuple[InboundMessage, ...]:
        return await self._inner.list_due_events(now_ms, limit)

    async def persist_snapshot(self, snapshot: RoutingSnapshot) -> None:
        await self._inner.persist_snapshot(snapshot)

    async def load_snapshot(self, config_hash: str) -> RoutingSnapshot | None:
        return await self._inner.load_snapshot(config_hash)

    async def backup(self, destination: Path) -> None:
        await self._inner.backup(destination)

    async def complete_routing(self, event_id: str, intents: tuple[DeliveryIntent, ...]) -> None:
        await self._inner.complete_routing(event_id, intents)
        self._observer.emit(RepositoryOutcome("complete_routing", 1, event_id=event_id))

    async def fail_routing(self, event_id: str, failure: RoutingFailure) -> None:
        await self._inner.fail_routing(event_id, failure)
        self._observer.emit(RepositoryOutcome(
            "fail_routing", 1, event_id=event_id, error_code=failure.code,
        ))

    async def read_snapshot_for_routing(self, config_hash: str) -> RoutingSnapshot | None:
        return await self._inner.read_snapshot_for_routing(config_hash)

    async def count_backlog(self) -> int:
        return await self._inner.count_backlog()
