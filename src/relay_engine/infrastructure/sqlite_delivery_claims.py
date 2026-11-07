from uuid import uuid4

from relay_engine.domain.errors import SendError
from relay_engine.domain.repository import CandidateQuery, ClaimQuery, DeliveryClaim
from relay_engine.infrastructure.delivery_preparation import (
    _DUE_ORDER,
    _SELECT_DELIVERY,
    _decode_delivery,
    _exclude,
)
from relay_engine.infrastructure.sqlite_delivery_results import _SqliteDeliveryResults
from relay_engine.infrastructure.sqlite_delivery_state import _ClaimKey, _execute, _kill_delivery


class _SqliteDeliveryClaims(_SqliteDeliveryResults):
    async def claim_due(self, query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
        selected = ""
        identities = () if query.delivery_ids is None else query.delivery_ids
        if identities:
            selected = f" AND d.id IN ({','.join('?' for _ in identities)})"
        claims: list[DeliveryClaim] = []
        async with self._session.transaction() as connection:
            async with connection.execute(
                _SELECT_DELIVERY + """ WHERE d.status IN ('pending', 'retry')
                AND d.next_attempt_at_ms <= ?""" + selected + _DUE_ORDER,
                (query.now_ms, *identities, query.limit),
            ) as cursor:
                rows = await cursor.fetchall()
            for values in rows:
                record = _decode_delivery(values)
                candidate = record.candidate
                delivery_id = candidate.request.delivery_id
                if record.attempts >= self._retry_policy.max_attempts:
                    await _kill_delivery(connection, delivery_id, "send_unknown", query.now_ms)
                    continue
                token = str(uuid4())
                cycle = record.attempts + 1
                async with connection.execute(
                    "SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM delivery_attempts "
                    "WHERE delivery_id = ?", (delivery_id,),
                ) as cursor:
                    ordinal_row = await cursor.fetchone()
                assert ordinal_row is not None
                ordinal: int = ordinal_row[0]
                await _execute(connection, """UPDATE deliveries SET status = 'sending',
                    attempts = ?, claim_token = ?, lease_until_ms = ?, updated_at_ms = ?
                    WHERE id = ? AND status IN ('pending', 'retry')""",
                    (cycle, token, query.now_ms + query.lease_ms, query.now_ms, delivery_id))
                await _execute(connection, """INSERT INTO delivery_attempts
                    (delivery_id, attempt_no, claim_token, started_at_ms, outcome)
                    VALUES (?, ?, ?, ?, 'started')""", (delivery_id, ordinal, token, query.now_ms))
                claims.append(DeliveryClaim(candidate.request, token, ordinal,
                    candidate.client_id, candidate.config_hash, cycle))
        return tuple(claims)

    async def recover_expired_claims(
        self, now_ms: int, *, limit: int = 1000, excluded_delivery_ids: tuple[str, ...] = (),
    ) -> int:
        CandidateQuery(now_ms, limit, excluded_delivery_ids=excluded_delivery_ids)
        changed = 0
        async with self._session.transaction() as connection:
            async with connection.execute(
                """SELECT id, claim_token FROM deliveries WHERE status = 'sending'
                AND lease_until_ms <= ?""" + _exclude("id", excluded_delivery_ids)
                + " ORDER BY lease_until_ms, created_at_ms, id LIMIT ?",
                (now_ms, *excluded_delivery_ids, limit),
            ) as cursor:
                rows = await cursor.fetchall()
            for row in rows:
                key = _ClaimKey(row[0], row[1])
                changed += await self._fail_current(
                    connection, key, SendError("unknown", code="lease_expired"), now_ms,
                )
        return changed
