import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from time import time_ns
from typing import Final

from pydantic import TypeAdapter, ValidationError

from relay_engine.contracts.repository import DurableInboxRepository
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, RoutingSnapshot, StorageError
from relay_engine.domain.models import InboundMessage, JsonContent, JsonValue
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.inbox_preparation import _prepare_batch, _prepare_snapshot
from relay_engine.infrastructure.sqlite_connection import SqliteSettings as SqliteSettings
from relay_engine.infrastructure.sqlite_connection import _drain, _open_connection, _storage_errors
from relay_engine.infrastructure.sqlite_migrations import _migrate
from relay_engine.infrastructure.sqlite_uow import _SqliteSession

_CHECKPOINT: Final = TypeAdapter[JsonValue](JsonValue)
_INSERT_EVENT: Final = """INSERT INTO incoming_events (
    id, source_id, dedup_key, external_id, occurred_at_ms, received_at_ms,
    payload_json, route_config_hash, route_next_attempt_at_ms
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_id, dedup_key) DO NOTHING"""


def _now_ms() -> int:
    return time_ns() // 1_000_000


def _check_backup_destination(database: Path, destination: Path) -> None:
    try:
        same_path = destination.resolve() == database.resolve()
    except RuntimeError:  # Python 3.12 reports symlink loops here.
        raise StorageError("io") from None
    if same_path or (
        destination.exists() and destination.samefile(database)
    ):
        raise ValueConstraintError("backup destination must differ from the live database")


class _SqliteInbox:
    def __init__(
        self, session: _SqliteSession, settings: SqliteSettings, clock: Callable[[], int]
    ) -> None:
        self._session = session
        self._settings = settings
        self._clock = clock

    async def commit_batch(self, commit: BatchCommit[DedupPolicy]) -> int:
        """Validate before BEGIN; cancellation after queued COMMIT may require idempotent replay."""
        prepared = _prepare_batch(commit, self._settings, self._clock())
        if not prepared.events and prepared.checkpoint_json is None:
            return 0
        inserted = 0
        async with self._session.transaction() as connection:
            for event in prepared.events:
                async with connection.execute(_INSERT_EVENT, event) as cursor:
                    inserted += cursor.rowcount
            if prepared.checkpoint_json is not None:
                async with connection.execute(
                    """INSERT INTO source_state(source_id, checkpoint_json, updated_at_ms)
                    VALUES (?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET
                    checkpoint_json = excluded.checkpoint_json,
                    updated_at_ms = excluded.updated_at_ms""",
                    (prepared.source_id, prepared.checkpoint_json, prepared.received_at_ms),
                ):
                    pass
        return inserted

    async def get_checkpoint(self, source_id: str) -> JsonValue:
        async with (
            self._session.read() as connection,
            connection.execute(
                "SELECT checkpoint_json FROM source_state WHERE source_id = ?", (source_id,)
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        encoded: str = row[0]
        try:
            return JsonContent(value=_CHECKPOINT.validate_json(encoded)).value
        except ValidationError:
            raise StorageError("corrupt") from None

    async def list_due_events(self, now_ms: int, limit: int) -> tuple[InboundMessage, ...]:
        if not 0 < limit <= 1000:
            raise ValueConstraintError("due scan limit must be between 1 and 1000")
        async with (
            self._session.read() as connection,
            connection.execute(
                """SELECT payload_json FROM incoming_events
                WHERE status = 'pending' AND route_next_attempt_at_ms <= ?
                ORDER BY route_next_attempt_at_ms, received_at_ms, id LIMIT ?""", (now_ms, limit)
            ) as cursor,
        ):
            rows = await cursor.fetchall()
        try:
            return tuple(InboundMessage.model_validate_json(row[0]) for row in rows)
        except ValidationError:
            raise StorageError("corrupt") from None

    async def persist_snapshot(self, snapshot: RoutingSnapshot) -> None:
        prepared = _prepare_snapshot(snapshot)
        async with self._session.transaction() as connection:
            async with connection.execute(
                """INSERT INTO routing_snapshots(config_hash, rules_json, created_at_ms)
                VALUES (?, ?, ?) ON CONFLICT(config_hash) DO NOTHING""",
                (prepared.config_hash, prepared.rules_json, self._clock()),
            ):
                pass
            async with connection.execute(
                "SELECT rules_json FROM routing_snapshots WHERE config_hash = ?",
                (prepared.config_hash,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None or row[0] != prepared.rules_json:
                raise StorageError("snapshot_conflict")

    async def _read_snapshot(self, config_hash: str) -> RoutingSnapshot | None:
        async with (
            self._session.read() as connection,
            connection.execute(
                "SELECT rules_json FROM routing_snapshots WHERE config_hash = ?", (config_hash,)
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        rules_json: str = row[0]
        return RoutingSnapshot(config_hash, rules_json)

    async def load_snapshot(self, config_hash: str) -> RoutingSnapshot | None:
        snapshot = await self._read_snapshot(config_hash)
        if snapshot is None:
            return None
        try:
            return _prepare_snapshot(snapshot)
        except ValueConstraintError:
            raise StorageError("corrupt") from None

    async def backup(self, destination: Path) -> None:
        with _storage_errors():
            await asyncio.to_thread(_check_backup_destination, self._settings.database, destination)
        async with (
            self._session.read() as connection,
            _open_connection(replace(self._settings, database=destination)) as target,
        ):
            await _drain(connection.backup(target))


@asynccontextmanager
async def _open_inbox_session(
    settings: SqliteSettings, clock: Callable[[], int]
) -> AsyncIterator[_SqliteSession]:
    async with _open_connection(settings) as connection:
        session = _SqliteSession(connection)
        try:
            await _migrate(session, clock())
            yield session
        finally:
            await _drain(session.aclose())


@asynccontextmanager
async def open_inbox(
    settings: SqliteSettings, *, clock: Callable[[], int] = _now_ms
) -> AsyncIterator[DurableInboxRepository[DedupPolicy]]:
    """Own one private serialized connection; return only the Phase 2 repository port."""
    async with _open_inbox_session(settings, clock) as session:
        yield _SqliteInbox(session, settings, clock)
