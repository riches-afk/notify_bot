import asyncio

from relay_engine.application.runtime import Runtime


def run() -> None:
    asyncio.run(Runtime().run())
