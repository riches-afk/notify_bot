import asyncio
import signal
from pathlib import Path
from types import FrameType

from relay_engine.application.runtime import Runtime
from relay_engine.application.runtime_hooks import ManagedRuntimeHooks


def run(
    config_path: Path, *, matrix_credentials: Path | None = None,
    managed: ManagedRuntimeHooks | None = None,
) -> None:
    runtime = (Runtime(config_path, matrix_credentials=matrix_credentials) if managed is None
               else Runtime(config_path, matrix_credentials=matrix_credentials, managed=managed))

    def stop(signum: int, frame: FrameType | None) -> None:
        runtime._signal_stop()

    previous_int = signal.signal(signal.SIGINT, stop)
    previous_term = signal.signal(signal.SIGTERM, stop)
    try:
        if managed is not None and managed.register():
            runtime.stop()
        asyncio.run(runtime.run())
    finally:
        if managed is None:
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)
