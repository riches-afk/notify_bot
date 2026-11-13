import asyncio
from collections.abc import Coroutine


async def drain[Result](operation: Coroutine[None, None, Result]) -> Result:
    task = asyncio.create_task(operation)
    settled = asyncio.gather(task, return_exceptions=True)
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    settled.result()
    result = task.result()
    if cancellation is not None:
        raise cancellation
    return result


async def settle[Result](
    task: asyncio.Task[Result], primary: BaseException | None = None,
) -> Result:
    settled = asyncio.gather(task, return_exceptions=True)
    interruption = primary
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if interruption is None:
                interruption = interrupted
    settled.result()
    if interruption is not None and (
        primary is None or task.cancelled() or task.exception() is not None
    ):
        raise interruption
    return task.result()


async def drain_primary[Result](
    operation: Coroutine[None, None, Result], primary: BaseException | None,
) -> Result:
    if primary is None:
        return await drain(operation)
    return await settle(asyncio.create_task(operation), primary)
