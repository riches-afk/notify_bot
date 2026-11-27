import os
import signal
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent
from relay_engine.domain.ctrl_values import CtrlBusy
from relay_engine.domain.runtime_status import ProcessIdentity, RuntimeStateError
from relay_engine.infrastructure import ctrl_pidfd, ctrl_spawn
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_pidfd import effective_uid as _effective_uid
from relay_engine.infrastructure.ctrl_security import private_descriptor, require_identity
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity


@dataclass(frozen=True, slots=True)
class OwnedChild:
    _process: subprocess.Popen[bytes]

    @property
    def pid(self) -> int:
        return self._process.pid

    def wait(self, timeout_seconds: float) -> ProcessExit | None:
        code = self._process.poll()
        if code is not None:
            return ProcessExit(code)
        try:
            descriptor = os.pidfd_open(self.pid, 0)
            try:
                if not ctrl_pidfd.wait_descriptor(descriptor, timeout_seconds):
                    return None
                return ProcessExit(self._process.wait())
            finally:
                os.close(descriptor)
        except OSError:
            raise ProcessError('wait') from None


@dataclass(slots=True)
class VerifiedProcess:
    """A scoped pidfd capability; closing it never signals or cancels the child."""

    identity: ProcessIdentity
    _descriptor: int
    _owned: OwnedChild | None
    active: bool = True

    def _check(self) -> None:
        if not self.active:
            raise ProcessError('handle')

    def terminate(self) -> bool:
        self._check()
        if ctrl_pidfd.wait_descriptor(self._descriptor, 0):
            return False
        try:
            signal.pidfd_send_signal(self._descriptor, signal.SIGTERM, None, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            raise ProcessError('signal') from None

    def wait(self, timeout_seconds: float) -> ProcessExit | None:
        self._check()
        if not ctrl_pidfd.wait_descriptor(self._descriptor, timeout_seconds):
            return None
        if self._owned is None:
            return ProcessExit(None)
        return self._owned.wait(0)


class CtrlProcesses:
    """Keep owned children reachable for reaping; registration alone grants signaling handles."""

    def __init__(self, files: CtrlFiles) -> None:
        self.files = files
        self._children: dict[str, OwnedChild] = {}

    def preflight(self) -> None:
        ctrl_pidfd.preflight()

    def spawn(self, launch_id: str) -> OwnedChild:
        self.preflight()
        self.reap()
        child = OwnedChild(ctrl_spawn.spawn(self.files, launch_id))
        self._children[launch_id] = child
        return child

    def reap(self) -> None:
        for child in self._children.values():
            child._process.poll()

    def _registration(self, launch_id: str, *, released: bool = False) -> CtrlChild:
        record = self.files.read(CtrlChild, launch_id=launch_id)
        intent = self.files.read(CtrlIntent, launch_id=launch_id)
        if (record is None or intent is None or record.effective_uid != os.geteuid()
                or record.identity.boot_id != intent.boot_id):
            raise ProcessError('identity')
        try:
            with (self.files._directory(launch_id) as directory,
                  private_descriptor(directory, 'reservation.lock') as descriptor):
                require_identity(descriptor, record.reservation)
            with self.files.lock('reservation', launch_id=launch_id) as reservation:
                if (reservation == CtrlBusy('reservation')) == released:
                    raise ProcessError('identity')
                if isinstance(reservation, CtrlLock) and reservation.identity != record.reservation:
                    raise ProcessError('identity')
        except OSError:
            raise ProcessError('identity') from None
        return record

    def observe_exit(self, launch_id: str) -> ProcessExit | None:
        record = self._registration(launch_id, released=True)
        if not ctrl_pidfd.physical_exit(record.identity, record.effective_uid):
            return None
        owned = self._children.get(launch_id)
        if owned is None:
            return ProcessExit(None)
        if owned.pid != record.identity.pid:
            raise ProcessError('identity')
        return owned.wait(0)

    @contextmanager
    def open(self, launch_id: str) -> Iterator[VerifiedProcess]:
        record = self._registration(launch_id)
        expected = record.identity
        try:
            own = process_identity(os.getpid())
            first = process_identity(expected.pid)
            if (first != expected or expected.boot_id != own.boot_id
                    or expected.pid_namespace != own.pid_namespace
                    or expected.time_namespace != own.time_namespace
                    or _effective_uid(expected.pid) != record.effective_uid):
                raise ProcessError('identity')
            holds_reservation = False
            with os.scandir(f'/proc/{expected.pid}/fd') as entries:
                for entry in entries:
                    try:
                        if file_identity(entry.stat()) == record.reservation:
                            holds_reservation = True
                            break
                    except FileNotFoundError:
                        continue
            if not holds_reservation:
                raise ProcessError('identity')
            descriptor = os.pidfd_open(expected.pid, 0)
        except (OSError, RuntimeStateError):
            raise ProcessError('identity') from None
        try:
            try:
                if (process_identity(expected.pid) != first
                        or _effective_uid(expected.pid) != record.effective_uid):
                    raise ProcessError('identity')
                if ctrl_pidfd.wait_descriptor(descriptor, 0):
                    raise ProcessError('exited')
            except (OSError, RuntimeStateError):
                raise ProcessError('identity') from None
            owned = self._children.get(launch_id)
            if owned is not None and (owned.pid != expected.pid
                                      or owned._process.poll() is not None):
                raise ProcessError('identity')
            handle = VerifiedProcess(expected, descriptor, owned)
            try:
                yield handle
            finally:
                handle.active = False
        finally:
            os.close(descriptor)
