import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.runtime_status import ProcessIdentity, RuntimeSnapshot, RuntimeStateError
from relay_engine.infrastructure.runtime_codec import SNAPSHOT, drain, encode_snapshot, physical_io
from relay_engine.infrastructure.runtime_files import (
    OwnerFiles,
    database_at,
    parent_directory,
    read_bytes,
    sidecar_directory,
)
from relay_engine.infrastructure.runtime_identity import process_identity, same_live_process


class Publisher:
    def __init__(self, files: OwnerFiles, identity: ProcessIdentity) -> None:
        self._files = files
        self._identity = identity
        self._run_id = uuid4().hex
        self._gate = asyncio.Lock()
        self._closed = False

    @property
    def identity(self) -> ProcessIdentity:
        return self._identity

    @property
    def run_id(self) -> str:
        return self._run_id

    async def publish(self, snapshot: RuntimeSnapshot) -> None:
        async with self._gate:
            if (self._closed or os.getpid() != self._identity.pid
                    or snapshot.identity != self._identity or snapshot.run_id != self._run_id):
                raise RuntimeStateError('publication')
            try:
                raw = encode_snapshot(snapshot)
                await physical_io(lambda: self._files.write(raw, snapshot.database))
            except (OSError, RuntimeStateError, ValueError):
                raise RuntimeStateError('publication') from None

    async def aclose(self) -> None:
        self._closed = True
        async with self._gate:
            await physical_io(self._files.close)


@asynccontextmanager
async def open_runtime_owner(database: Path) -> AsyncIterator[RuntimePublisher]:
    """Hold a cooperative Linux owner through physical exit without creating/opening SQLite.

    Requires a trusted local WAL filesystem. Reject symlinks and hardlinked databases;
    live DB/directory/lock swaps and forking an owner are unsupported. Sampling timestamps
    belong to the caller's event loop; this context starts no periodic work or signals.
    """
    files = OwnerFiles(database)
    publisher: Publisher | None = None
    completed = False
    try:
        try:
            await physical_io(files.acquire)
        except (OSError, RuntimeStateError, ValueError):
            raise RuntimeStateError('ownership') from None
        identity = await physical_io(lambda: process_identity(os.getpid()))
        publisher = Publisher(files, identity)
        yield publisher
        completed = True
    finally:
        primary = None if completed else sys.exception()
        try:
            if publisher is None:
                await physical_io(files.close)
            else:
                await drain(publisher.aclose())
        except OSError:
            if primary is None:
                raise RuntimeStateError('ownership') from None
        except (RuntimeStateError, asyncio.CancelledError):
            if primary is None:
                raise


async def read_runtime_snapshot(database: Path) -> RuntimeSnapshot | None:
    """Return bounded, live-provenance observations, retaining stale samples for status.

    Missing/invalid state never creates files or affects independent durable DB gauges.
    Callers assess phase and CLOCK_BOOTTIME age only after this same-boot/time-namespace
    check, rejecting future/negative ages. Public probes are observations, not liveness
    leases; before/after DB identities detect changes, not unsupported adversarial swaps.
    """
    def read() -> RuntimeSnapshot | None:
        try:
            with parent_directory(database) as parent:
                before = database_at(parent, database.name)
                with sidecar_directory(parent, database.name) as directory:
                    snapshot = SNAPSHOT.validate_json(read_bytes(directory), strict=True)
                alive = same_live_process(snapshot.identity)
            with parent_directory(database) as parent:
                after = database_at(parent, database.name)
            if before == after == snapshot.database and alive:
                return snapshot
            return None
        except (OSError, RuntimeStateError, ValueError):
            return None

    return await physical_io(read)
