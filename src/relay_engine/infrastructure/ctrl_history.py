import fcntl
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Final

from pydantic import Field, ValidationError

from relay_engine.domain.ctrl_diagnostics import RecordDetail
from relay_engine.domain.ctrl_history_policy import (
    HISTORY_LIMIT,
    MAX_HISTORY_CHARS,
    admitted_history,
)
from relay_engine.domain.ctrl_values import CtrlValue, Version
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    ctrl_resource,
    filesystem_error,
    record_error,
)
from relay_engine.infrastructure.ctrl_records import RecordPublication, publish_bytes
from relay_engine.infrastructure.ctrl_security import (
    descriptor_identity,
    descriptor_stat,
    private_descriptor,
    require_identity,
)

MAX_HISTORY_BYTES: Final = 1_048_576


class _Line(CtrlValue):
    version: Version
    line: str = Field(max_length=MAX_HISTORY_CHARS)


def _read(directory: int) -> bytes:
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(private_descriptor(
                directory, 'history.jsonl', optional=True))
        except FileNotFoundError:
            return b''
        before = descriptor_stat(descriptor, ctrl_resource('history.jsonl'))
        try:
            if before.st_size > MAX_HISTORY_BYTES:
                raise record_error(ctrl_resource('history.jsonl'), 'read', RecordDetail(
                    code='record_too_large', size_bytes=before.st_size,
                    limit_bytes=MAX_HISTORY_BYTES))
            raw = os.read(descriptor, MAX_HISTORY_BYTES + 1)
            after = descriptor_stat(descriptor, ctrl_resource('history.jsonl'))
            if (len(raw) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns):
                raise record_error(ctrl_resource('history.jsonl'), 'read',
                                   RecordDetail(code='record_inconsistent'))
            return raw
        except OSError as error:
            raise filesystem_error(ctrl_resource('history.jsonl'), 'read', error=error,
                                   category='record') from None


def _decode(raw: bytes) -> tuple[str, ...]:
    lines: list[str] = []
    for entry in raw.split(b'\n'):
        if not entry:
            continue
        try:
            line = _Line.model_validate_json(entry).line
        except (ValidationError, ValueError):
            continue
        safe = admitted_history(line)
        if safe is not None:
            lines.append(safe)
    return tuple(lines[-HISTORY_LIMIT:])


def _encode(lines: tuple[str, ...]) -> bytes:
    return b''.join(_Line(version=2, line=line).model_dump_json().encode() + b'\n'
                    for line in lines)


@dataclass(frozen=True, slots=True)
class CtrlHistory:
    """Serialize bounded history RMW and clear under the existing stable history inode."""

    files: CtrlFiles

    @contextmanager
    def _locked(self) -> Iterator[tuple[int, CtrlLock]]:
        with (self.files._directory() as directory,
              private_descriptor(directory, 'history.lock') as descriptor):
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            except OSError as error:
                raise filesystem_error(ctrl_resource('history.lock'), 'lock', error=error,
                                       category='lock') from None
            lock = CtrlLock('history', None, descriptor,
                            descriptor_identity(descriptor, ctrl_resource('history.lock')),
                            descriptor_identity(directory, ctrl_resource('notify_bot_ctrl')))
            lock.check(directory)
            try:
                yield directory, lock
            finally:
                lock.active = False

    def _publish(self, directory: int, lock: CtrlLock, raw: bytes) -> None:
        def check() -> None:
            with self.files._directory() as current:
                require_identity(current, descriptor_identity(
                    directory, ctrl_resource('notify_bot_ctrl')))
                lock.check(current)
                _read(current)

        publish_bytes(directory, RecordPublication('history.jsonl', raw,
                                                   ctrl_resource('history.jsonl')), check)

    def read(self) -> tuple[str, ...]:
        with self._locked() as (directory, lock):
            raw = _read(directory)
            lines = _decode(raw)
            clean = _encode(lines)
            if raw != clean:
                self._publish(directory, lock, clean)
            return lines

    def append(self, line: str) -> tuple[str, ...]:
        safe = admitted_history(line)
        if safe is None:
            return self.read()
        with self._locked() as (directory, lock):
            lines = (*_decode(_read(directory)), safe)[-HISTORY_LIMIT:]
            self._publish(directory, lock, _encode(lines))
            return lines

    def clear(self) -> None:
        with self._locked() as (directory, lock):
            _read(directory)
            self._publish(directory, lock, b'')
