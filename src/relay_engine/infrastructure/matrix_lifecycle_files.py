import json
import os
from typing import Final, Protocol
from uuid import uuid4

from pydantic import ValidationError

from relay_engine.domain.matrix_lifecycle import MatrixLifecycleState, MatrixStorageError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, private_file

LIFECYCLE_NAME: Final = '.lifecycle.json'
MAX_LIFECYCLE_BYTES: Final = 4_194_304


class LifecycleRoot(Protocol):
    @property
    def directory(self) -> int: ...

    def check(self, *, exclusive: bool = False) -> None: ...


def _unique_fields(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for name, value in pairs:
        if name in result:
            raise MatrixStorageError('state')
        result[name] = value
    return result


def read_matrix_lifecycle(root: LifecycleRoot) -> MatrixLifecycleState:
    root.check()
    with private_file(root.directory, LIFECYCLE_NAME) as descriptor:
        length = os.fstat(descriptor).st_size
        if length > MAX_LIFECYCLE_BYTES:
            raise MatrixStorageError('state')
        raw = bytearray()
        while len(raw) < length:
            chunk = os.read(descriptor, length - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) != length or os.fstat(descriptor).st_size != length:
            raise MatrixStorageError('state')
    try:
        json.loads(raw, object_pairs_hook=_unique_fields)
        return MatrixLifecycleState.model_validate_json(raw, strict=True)
    except (ValidationError, ValueError, UnicodeError, RecursionError):
        raise MatrixStorageError('state') from None


def publish_matrix_lifecycle(
    root: LifecycleRoot, state: MatrixLifecycleState, previous: MatrixLifecycleState | None,
) -> None:
    root.check(exclusive=True)
    raw = state.model_dump_json().encode()
    if len(raw) > MAX_LIFECYCLE_BYTES:
        raise MatrixStorageError('state')
    name = f'.lifecycle.{uuid4().hex}.tmp'
    descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                         0o600, dir_fd=root.directory)
    pending = True
    try:
        with private_file(root.directory, name):
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written == 0:
                    raise MatrixStorageError('filesystem')
                view = view[written:]
            os.fsync(descriptor)
            root.check(exclusive=True)
            try:
                current = read_matrix_lifecycle(root)
            except FileNotFoundError:
                current = None
            if current != previous:
                raise MatrixStorageError('changed')
            os.replace(name, LIFECYCLE_NAME, src_dir_fd=root.directory, dst_dir_fd=root.directory)
            pending = False
            os.fsync(root.directory)
    finally:
        os.close(descriptor)
        if pending:
            os.unlink(name, dir_fd=root.directory)
