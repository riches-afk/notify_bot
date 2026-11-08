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
