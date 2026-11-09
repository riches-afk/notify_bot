import asyncio
from collections.abc import Callable, Coroutine
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.runtime_status import RuntimeSnapshot, RuntimeStateError

MAX_SNAPSHOT_BYTES: Final = 262_144
SNAPSHOT: Final = TypeAdapter(RuntimeSnapshot)


async def drain[T](operation: Coroutine[None, None, T]) -> T:
    """Own the thread task and retrieve late errors before propagating repeated cancellation."""
    task = asyncio.create_task(operation)
    collector = asyncio.gather(task, return_exceptions=True)
    cancelled = False
    while not collector.done():
        try:
            await asyncio.shield(collector)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


async def physical_io[T](operation: Callable[[], T]) -> T:
    return await drain(asyncio.to_thread(operation))


def encode_snapshot(snapshot: RuntimeSnapshot) -> bytes:
    """Bound serialization conservatively before allocating the complete JSON buffer."""
    identity, telemetry = snapshot.identity, snapshot.telemetry
    numbers = (identity.pid, identity.start_ticks, snapshot.database.device,
               snapshot.database.inode, identity.pid_namespace.device,
               identity.pid_namespace.inode, identity.time_namespace.device,
               identity.time_namespace.inode, snapshot.sampled_at_ms,
               snapshot.sampled_boottime_ns, telemetry.as_of_ms)
    budget = (1024 + 6 * (len(snapshot.run_id) + len(identity.boot_id)
                         + len(snapshot.config_hash) + len(snapshot.phase))
              + sum(value.bit_length() // 3 + 2 for value in numbers))
    for operation in telemetry.operations:
        budget += (128 + 6 * len(operation.operation)
                   + operation.calls.bit_length() // 3 + operation.affected.bit_length() // 3)
        if budget > MAX_SNAPSHOT_BYTES:
            raise RuntimeStateError('publication')
    for source in telemetry.sources:
        budget += 128 + 6 * len(source.source_id)
        if source.last_success_at_ms is not None:
            budget += source.last_success_at_ms.bit_length() // 3 + 2
        if budget > MAX_SNAPSHOT_BYTES:
            raise RuntimeStateError('publication')
    if budget > MAX_SNAPSHOT_BYTES:
        raise RuntimeStateError('publication')
    raw = SNAPSHOT.dump_json(snapshot, warnings='error')
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise RuntimeStateError('publication')
    SNAPSHOT.validate_json(raw, strict=True)
    return raw
