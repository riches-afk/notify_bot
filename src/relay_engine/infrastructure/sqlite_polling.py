import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from relay_engine.contracts.polling import PollingStorage
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_delivery import _SqliteDelivery
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, _now_ms, _open_inbox_session
from relay_engine.infrastructure.sqlite_routing import _jitter, _SqliteRoutingInbox


class _RejectPollingSql(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


class _SqlitePollingInbox(_SqliteRoutingInbox):
    async def count_backlog(self) -> int:
        async with (
            self._session.read() as connection,
            connection.execute("""SELECT
                (SELECT COUNT(*) FROM incoming_events WHERE status = 'pending') +
                (SELECT COUNT(*) FROM deliveries WHERE status IN ('pending', 'retry', 'sending'))
            """) as cursor,
        ):
            row = await cursor.fetchone()
        assert row is not None
        backlog: int = row[0]
        return backlog


@asynccontextmanager
async def open_polling_storage(
    settings: SqliteSettings, *, routing_retry_policy: RoutingRetryPolicy,
    delivery_retry_policy: DeliveryRetryPolicy, clock: Callable[[], int] = _now_ms,
    jitter: Callable[[], float] = _jitter,
) -> AsyncIterator[PollingStorage]:
    """Suppress the shared aiosqlite logger through physical close, including unrelated users.

    Its worker thread logs SQL parameters outside the caller's ContextVars. Each polling
    context owns its filter; this guards the audited logger, not arbitrary plugin logs.
    """
    logger = logging.getLogger("aiosqlite")
    reject = _RejectPollingSql()
    logger.addFilter(reject)
    try:
        async with _open_inbox_session(settings, clock) as session:
            yield PollingStorage(
                inbox=_SqlitePollingInbox(
                    session, settings, clock, retry_policy=routing_retry_policy, jitter=jitter,
                ),
                deliveries=_SqliteDelivery(
                    session, delivery_retry_policy, clock=clock, jitter=jitter,
                ),
            )
    finally:
        logger.removeFilter(reject)
