from collections.abc import Callable
from typing import Literal, assert_never

import aiosqlite

from relay_engine.domain.delivery_errors import delivery_error_summary
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.dlq import DeliveryAttemptOutcome
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import DeliveryCandidate, DeliveryClaim
from relay_engine.infrastructure.delivery_preparation import (
    _SELECT_DELIVERY,
    _decode_delivery,
    _prepare_error,
)
from relay_engine.infrastructure.sqlite_delivery_state import (
    _ClaimKey,
    _current_cycle,
    _dead_letter,
    _execute,
    _finish_attempt,
    _kill_delivery,
)
from relay_engine.infrastructure.sqlite_uow import _SqliteSession


class _SqliteDeliveryResults:
    def __init__(
        self, session: _SqliteSession, retry_policy: DeliveryRetryPolicy,
        *, clock: Callable[[], int], jitter: Callable[[], float],
    ) -> None:
        self._session = session
        self._retry_policy = retry_policy
        self._clock = clock
        self._jitter = jitter

    async def finish_success(self, claim: DeliveryClaim, result: SendResult) -> bool:
        key = _ClaimKey(claim.request.delivery_id, claim.claim_token)
        remote_id = result.remote_message_id
        async with self._session.transaction() as connection:
            if await _current_cycle(connection, key) is None:
                return False
            now = self._clock()
            await _finish_attempt(connection, key, "success", now)
            await _execute(connection, """UPDATE deliveries SET status = 'succeeded',
                remote_message_id = ?, lease_until_ms = NULL, claim_token = NULL,
                last_error_code = NULL, last_error_summary = NULL,
                completed_at_ms = ?, updated_at_ms = ?
                WHERE id = ? AND status = 'sending' AND claim_token = ?""",
                (remote_id, now, now, *key))
        return True

    async def finish_failure(self, claim: DeliveryClaim, error: SendError) -> bool:
        prepared = _prepare_error(error)
        key = _ClaimKey(claim.request.delivery_id, claim.claim_token)
        async with self._session.transaction() as connection:
            changed = await self._fail_current(connection, key, prepared, self._clock())
        return changed

    async def _fail_current(
        self, connection: aiosqlite.Connection, key: _ClaimKey, error: SendError, now: int,
    ) -> bool:
        attempts = await _current_cycle(connection, key)
        if attempts is None:
            return False
        status: Literal["retry", "dead"] = "retry"
        outcome: DeliveryAttemptOutcome = "retry"
        retry_after = None
        completed: int | None = None
        match error.category:
            case "permanent":
                status = "dead"
            case "unknown":
                outcome = "unknown"
            case "rate_limited":
                retry_after = error.retry_after_seconds
            case "transient":
                retry_after = None
            case category_unreachable:
                assert_never(category_unreachable)
        if attempts >= self._retry_policy.max_attempts:
            status = "dead"
        match status:
            case "dead":
                due = now
                completed = now
                match error.category:
                    case "unknown":
                        outcome = "unknown"
                    case "permanent" | "transient" | "rate_limited":
                        outcome = "dead"
                    case dead_category_unreachable:
                        assert_never(dead_category_unreachable)
            case "retry":
                due = now + self._retry_policy.delay_ms(
                    attempts, self._jitter(), retry_after_seconds=retry_after,
                )
                completed = None
            case schedule_unreachable:
                assert_never(schedule_unreachable)
        await _finish_attempt(connection, key, outcome, now, error.code)
        await _execute(connection, """UPDATE deliveries SET status = ?,
            next_attempt_at_ms = ?, completed_at_ms = ?, updated_at_ms = ?,
            lease_until_ms = NULL, claim_token = NULL, last_error_code = ?, last_error_summary = ?
            WHERE id = ? AND status = 'sending' AND claim_token = ?""",
            (status, due, completed, now, error.code, delivery_error_summary(error.code), *key))
        match status:
            case "dead":
                await _dead_letter(connection, key.delivery_id, error.code, now)
            case "retry":
                return True
            case status_unreachable:
                assert_never(status_unreachable)
        return True

    async def reject_delivery(self, candidate: DeliveryCandidate, error: SendError) -> bool:
        prepared = _prepare_error(error)
        match prepared.category:
            case "permanent":
                code = prepared.code
            case "transient" | "rate_limited" | "unknown":
                raise ValueConstraintError("delivery preflight rejection must be permanent")
            case unreachable:
                assert_never(unreachable)
        async with self._session.transaction() as connection:
            now = self._clock()
            async with connection.execute(
                _SELECT_DELIVERY + """ WHERE d.id = ? AND d.status IN ('pending', 'retry')
                AND d.next_attempt_at_ms <= ?""", (candidate.request.delivery_id, now),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None or _decode_delivery(row).candidate != candidate:
                return False
            await _kill_delivery(connection, candidate.request.delivery_id, code, now)
        return True

    async def release_unstarted(self, claim: DeliveryClaim) -> bool:
        key = _ClaimKey(claim.request.delivery_id, claim.claim_token)
        async with self._session.transaction() as connection:
            if await _current_cycle(connection, key) is None:
                return False
            now = self._clock()
            await _finish_attempt(connection, key, "unknown", now, "send_not_started")
            await _execute(connection, """UPDATE deliveries SET status = 'pending',
                attempts = attempts - 1, next_attempt_at_ms = ?, updated_at_ms = ?,
                lease_until_ms = NULL, claim_token = NULL, completed_at_ms = NULL,
                last_error_code = NULL, last_error_summary = NULL
                WHERE id = ? AND status = 'sending' AND claim_token = ?""", (now, now, *key))
        return True
