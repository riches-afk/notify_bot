import errno
import math
import os
import selectors
import signal
import sys
from pathlib import Path
from typing import Literal

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ObservedEffects,
    ProcessDetail,
    normalize_os_cause,
)
from relay_engine.domain.runtime_status import ProcessIdentity, RuntimeStateError
from relay_engine.infrastructure.ctrl_process_diagnostics import (
    identity_unavailable,
    process_descriptor,
    process_diagnostic,
)
from relay_engine.infrastructure.runtime_identity import process_identity, start_ticks


def effective_uid(pid: int) -> int:
    try:
        with Path(f'/proc/{pid}/status').open('rb') as stream:
            raw = stream.read(65536)
    except OSError as error:
        raise ProcessError('identity', diagnostic=identity_unavailable(
            'registration', error)) from None
    for line in raw.splitlines():
        if line.startswith(b'Uid:'):
            fields = line.split()
            if len(fields) == 5 and fields[2].isdigit():
                return int(fields[2])
            break
    raise ProcessError('identity', diagnostic=identity_unavailable('registration'))


def physical_exit(expected: ProcessIdentity, uid: int) -> bool:
    """Use ESRCH or a readable birth-matched pidfd; never grant a signal capability."""
    try:
        with Path('/proc/self/status').open('rb') as stream:
            namespace_pids = [line.split()[1:] for line in stream.read(65536).splitlines()
                              if line.startswith(b'NSpid:')]
        if namespace_pids != [[str(os.getpid()).encode()]]:
            raise ProcessError('identity', diagnostic=process_diagnostic(
                'process_identity_mismatch', 'identity'))
        own = process_identity(os.getpid())
        if (expected.boot_id != own.boot_id or expected.pid_namespace != own.pid_namespace
                or expected.time_namespace != own.time_namespace):
            raise ProcessError('identity', diagnostic=process_diagnostic(
                'process_identity_mismatch', 'identity'))
        try:
            descriptor = os.pidfd_open(expected.pid, 0)
        except ProcessLookupError:
            return True
        except OSError as error:
            raise ProcessError('identity', diagnostic=process_diagnostic(
                'process_handle_failed', 'open', error)) from None
        with process_descriptor(descriptor):
            with Path(f'/proc/{expected.pid}/stat').open('rb') as stream:
                birth = start_ticks(stream.read(4096), expected.pid, include_exited=True)
            if birth != expected.start_ticks or effective_uid(expected.pid) != uid:
                raise ProcessError('identity', diagnostic=process_diagnostic(
                    'process_identity_mismatch', 'identity'))
            # Zombie time-namespace links disappear; original birth plus pidfd proves exit.
            if wait_descriptor(descriptor, 0):
                return True
            if process_identity(expected.pid) != expected:
                raise ProcessError('identity', diagnostic=process_diagnostic(
                    'process_identity_mismatch', 'identity'))
            return False
    except OSError as error:
        raise ProcessError('identity', diagnostic=identity_unavailable(
            'observation', error)) from None
    except RuntimeStateError:
        raise ProcessError('identity', diagnostic=identity_unavailable('observation')) from None


def wait_descriptor(descriptor: int, timeout_seconds: float) -> bool:
    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        raise ProcessError('wait', diagnostic=process_diagnostic('process_wait_failed', 'wait'))
    try:
        with selectors.DefaultSelector() as observer:
            observer.register(descriptor, selectors.EVENT_READ)
            return bool(observer.select(timeout_seconds))
    except OSError as error:
        raise ProcessError('wait', diagnostic=process_diagnostic(
            'process_wait_failed', 'wait', error)) from None


def _capability_error(
    capability: Literal['pidfd_open', 'pidfd_send_signal'], error: OSError | None = None,
) -> ProcessError:
    return ProcessError('capability', diagnostic=CtrlDiagnostic(
        stage='spawn', operation='preflight', resource=DiagnosticResource(kind='process'),
        detail=ProcessDetail(code='process_capability_unavailable', capability=capability),
        os_cause='unsupported' if error is None else normalize_os_cause(error),
        effects=ObservedEffects(child_spawned=False, signal_sent=False),
        next_action='check_capabilities',
    ))


def preflight() -> None:
    """Probe pidfd open/poll and the signal syscall without sending a signal to any process."""
    if sys.platform != 'linux' or not hasattr(os, 'pidfd_open'):
        raise _capability_error('pidfd_open')
    if not hasattr(signal, 'pidfd_send_signal'):
        raise _capability_error('pidfd_send_signal')
    try:
        descriptor = os.pidfd_open(os.getpid(), 0)
        with process_descriptor(descriptor):
            try:
                wait_descriptor(descriptor, 0)
            except ProcessError as error:
                raise ProcessError('capability', diagnostic=error.diagnostic) from None
            # EBADF proves the syscall is available without delivering even a probe signal.
            try:
                signal.pidfd_send_signal(-1, signal.SIGTERM, None, 0)
            except OSError as error:
                if error.errno != errno.EBADF:
                    raise _capability_error('pidfd_send_signal', error) from None
    except OSError as error:
        raise _capability_error('pidfd_open', error) from None
