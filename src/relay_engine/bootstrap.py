import asyncio
import signal
from pathlib import Path
from types import FrameType

from relay_engine.application.runtime import Runtime


def run(config_path: Path) -> None:
    runtime = Runtime(config_path)

    def stop(signum: int, frame: FrameType | None) -> None:
        runtime._signal_stop()

    previous_int = signal.signal(signal.SIGINT, stop)
    previous_term = signal.signal(signal.SIGTERM, stop)
    try:
        asyncio.run(runtime.run())
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
