import errno
import math
import os
import selectors
import signal
import sys

from relay_engine.contracts.ctrl_process import ProcessError


def wait_descriptor(descriptor: int, timeout_seconds: float) -> bool:
    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        raise ProcessError('wait')
    try:
        with selectors.DefaultSelector() as observer:
            observer.register(descriptor, selectors.EVENT_READ)
            return bool(observer.select(timeout_seconds))
    except OSError:
        raise ProcessError('wait') from None


def preflight() -> None:
    """Probe pidfd open/poll and the signal syscall without sending a signal to any process."""
    if (sys.platform != 'linux' or not hasattr(os, 'pidfd_open')
            or not hasattr(signal, 'pidfd_send_signal')):
        raise ProcessError('capability')
    try:
        descriptor = os.pidfd_open(os.getpid(), 0)
        try:
            wait_descriptor(descriptor, 0)
            # EBADF proves the syscall is available without delivering even a probe signal.
            try:
                signal.pidfd_send_signal(-1, signal.SIGTERM, None, 0)
            except OSError as error:
                if error.errno != errno.EBADF:
                    raise ProcessError('capability') from None
        finally:
            os.close(descriptor)
    except (OSError, ProcessError):
        raise ProcessError('capability') from None
