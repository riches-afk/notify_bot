import asyncio
import signal
from pathlib import Path
from types import FrameType

from relay_engine.application.runtime import Runtime


def run(config_path: Path, *, matrix_credentials: Path | None = None) -> None:
    runtime = Runtime(config_path, matrix_credentials=matrix_credentials)

    def stop(signum: int, frame: FrameType | None) -> None:
        runtime._signal_stop()

    previous_int = signal.signal(signal.SIGINT, stop)
    previous_term = signal.signal(signal.SIGTERM, stop)
    try:
        asyncio.run(runtime.run())
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
