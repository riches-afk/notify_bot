import asyncio
import signal
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def identity_signals() -> Iterator[None]:
    """Cancel once and retain signal ownership through SDK, inbox and root drain."""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None
    interrupted = False

    def interrupt() -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            task.cancel()

    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        for signum in previous:
            loop.add_signal_handler(signum, interrupt)
        yield
    finally:
        for signum, handler in previous.items():
            loop.remove_signal_handler(signum)
            signal.signal(signum, handler)
