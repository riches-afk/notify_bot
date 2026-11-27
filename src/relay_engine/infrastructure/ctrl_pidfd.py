import errno
import math
import os
import selectors
import signal
import sys
from pathlib import Path

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.runtime_status import ProcessIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_identity import process_identity, start_ticks


def effective_uid(pid: int) -> int:
    with Path(f'/proc/{pid}/status').open('rb') as stream:
        raw = stream.read(65536)
    for line in raw.splitlines():
        if line.startswith(b'Uid:'):
            fields = line.split()
            if len(fields) == 5 and fields[2].isdigit():
                return int(fields[2])
            break
    raise ProcessError('identity')


def physical_exit(expected: ProcessIdentity, uid: int) -> bool:
    """Use ESRCH or a readable birth-matched pidfd; never grant a signal capability."""
    try:
        with Path('/proc/self/status').open('rb') as stream:
            namespace_pids = [line.split()[1:] for line in stream.read(65536).splitlines()
                              if line.startswith(b'NSpid:')]
        if namespace_pids != [[str(os.getpid()).encode()]]:
            raise ProcessError('identity')
        own = process_identity(os.getpid())
        if (expected.boot_id != own.boot_id or expected.pid_namespace != own.pid_namespace
                or expected.time_namespace != own.time_namespace):
            raise ProcessError('identity')
        try:
            descriptor = os.pidfd_open(expected.pid, 0)
        except ProcessLookupError:
            return True
        try:
            with Path(f'/proc/{expected.pid}/stat').open('rb') as stream:
                birth = start_ticks(stream.read(4096), expected.pid, include_exited=True)
            if birth != expected.start_ticks or effective_uid(expected.pid) != uid:
                raise ProcessError('identity')
            # Zombie time-namespace links disappear; original birth plus pidfd proves exit.
            if wait_descriptor(descriptor, 0):
                return True
            if process_identity(expected.pid) != expected:
                raise ProcessError('identity')
            return False
        finally:
            os.close(descriptor)
    except (OSError, RuntimeStateError):
        raise ProcessError('identity') from None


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
