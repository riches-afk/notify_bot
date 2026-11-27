import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final
from uuid import uuid4

from pydantic import Field, ValidationError

from relay_engine.domain.ctrl_history_policy import (
    HISTORY_LIMIT,
    MAX_HISTORY_CHARS,
    admitted_history,
)
from relay_engine.domain.ctrl_values import CtrlError, CtrlValue, Version
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_security import private_descriptor, require_identity
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, file_identity

MAX_HISTORY_BYTES: Final = 1_048_576


class _Line(CtrlValue):
    version: Version
    line: str = Field(max_length=MAX_HISTORY_CHARS)


def _read(directory: int) -> bytes:
    try:
        with private_descriptor(directory, 'history.jsonl') as descriptor:
            before = os.fstat(descriptor)
            if before.st_size > MAX_HISTORY_BYTES:
                raise CtrlError('record')
            raw = os.read(descriptor, MAX_HISTORY_BYTES + 1)
            after = os.fstat(descriptor)
            if (len(raw) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns):
                raise CtrlError('record')
            return raw
    except FileNotFoundError:
        return b''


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
    return b''.join(_Line(version=1, line=line).model_dump_json().encode() + b'\n'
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
                lock = CtrlLock('history', None, descriptor,
                                file_identity(os.fstat(descriptor)),
                                file_identity(os.fstat(directory)))
                lock.check(directory)
                yield directory, lock
            except OSError:
                raise CtrlError('publication') from None

    def _publish(self, directory: int, lock: CtrlLock, raw: bytes) -> None:
        name = f'.history-{uuid4().hex}'
        pending = True
        descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600, dir_fd=directory)
        try:
            with private_descriptor(directory, name):
                view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written == 0:
                    raise CtrlError('publication')
                view = view[written:]
            os.fsync(descriptor)
            with self.files._directory() as current:
                require_identity(current, file_identity(os.fstat(directory)))
                lock.check(current)
                _read(current)
            os.replace(name, 'history.jsonl', src_dir_fd=directory, dst_dir_fd=directory)
            pending = False
            os.fsync(directory)
        finally:
            os.close(descriptor)
            if pending:
                os.unlink(name, dir_fd=directory)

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
