from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from random import uniform
from typing import Final

from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.repository import CandidateQuery, DeliveryCandidate
from relay_engine.infrastructure.delivery_preparation import (
    _DUE_ORDER,
    _SELECT_DELIVERY,
    _decode_delivery,
    _exclude,
)
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery_claims import _SqliteDeliveryClaims
from relay_engine.infrastructure.sqlite_inbox import _now_ms, _open_inbox_session

_DEFAULT_RETRY_POLICY: Final = DeliveryRetryPolicy()


class _SqliteDelivery(_SqliteDeliveryClaims):
    async def list_due_candidates(self, query: CandidateQuery) -> tuple[DeliveryCandidate, ...]:
        async with (
            self._session.read() as connection,
            connection.execute(
                _SELECT_DELIVERY + """ WHERE d.status IN ('pending', 'retry')
                AND d.next_attempt_at_ms <= ?"""
                + _exclude("d.client_id", query.excluded_client_ids)
                + _exclude("d.target_id", query.excluded_target_ids)
                + _exclude("d.id", query.excluded_delivery_ids) + _DUE_ORDER,
                (query.now_ms, *query.excluded_client_ids, *query.excluded_target_ids,
                 *query.excluded_delivery_ids, query.limit),
            ) as cursor,
        ):
            rows = await cursor.fetchall()
        return tuple(_decode_delivery(row).candidate for row in rows)

    async def read_snapshot_for_delivery(self, config_hash: str) -> RoutingSnapshot | None:
        async with (
            self._session.read() as connection,
            connection.execute(
                "SELECT rules_json FROM routing_snapshots WHERE config_hash = ?", (config_hash,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        rules_json: str = row[0]
        return RoutingSnapshot(config_hash, rules_json)


def _jitter() -> float:
    return uniform(0.8, 1.2)


@asynccontextmanager
async def open_delivery_inbox(
    settings: SqliteSettings, *, retry_policy: DeliveryRetryPolicy = _DEFAULT_RETRY_POLICY,
    clock: Callable[[], int] = _now_ms, jitter: Callable[[], float] = _jitter,
) -> AsyncIterator[DeliveryRepository]:
    async with _open_inbox_session(settings, clock) as session:
        yield _SqliteDelivery(session, retry_policy, clock=clock, jitter=jitter)
