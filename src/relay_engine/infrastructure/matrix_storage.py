import fcntl
import os
import re
import secrets
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE
from typing import Final

from relay_engine.domain.matrix_lifecycle import (
    MatrixDeletionBinding,
    MatrixLifecycleState,
    MatrixStorageError,
)
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.matrix_lifecycle_files import (
    publish_matrix_lifecycle,
    read_matrix_lifecycle,
)
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, parent_directory, private_file

ROOT_LOCK_NAME: Final = '.maintenance.lock'
_ROOT_MARKER: Final = b'matrix-root-v1\n'


@contextmanager
def _boundary() -> Iterator[None]:
    try:
        yield
    except BlockingIOError:
        raise MatrixStorageError('locked') from None
    except (OSError, RuntimeStateError):
        raise MatrixStorageError('filesystem') from None


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    with parent_directory(path / '.metadata') as directory:
        if S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise MatrixStorageError('filesystem')
        yield directory


def validate_matrix_root(layout: MatrixStorageLayout) -> None:
    """Validate the preexisting root without creating or opening coordination state."""
    with _boundary(), _directory(layout.base_path):
        return


class MatrixRootLease:
    """Hold the gate through physical drain; only exclusive leases mutate lifecycle state."""

    def __init__(self, layout: MatrixStorageLayout, directory: int, lock: int) -> None:
        self.layout = layout
        self.directory = directory
        self._lock = lock
        self._exclusive = False
        self._closed = False

    def check(self, *, exclusive: bool = False) -> None:
        if self._closed:
            raise MatrixStorageError('filesystem')
        if exclusive and not self._exclusive:
            raise MatrixStorageError('exclusive')
        with _boundary(), _directory(self.layout.base_path) as directory:
            if not os.path.samestat(os.fstat(directory), os.fstat(self.directory)):
                raise MatrixStorageError('changed')
            with private_file(directory, ROOT_LOCK_NAME) as lock:
                if not os.path.samestat(os.fstat(lock), os.fstat(self._lock)):
                    raise MatrixStorageError('changed')

    def read(self) -> MatrixLifecycleState:
        with _boundary():
            state = read_matrix_lifecycle(self)
            if any(item.root_path != str(self.layout.base_path)
                   for item in state.pending_deletions):
                raise MatrixStorageError('binding')
            return state

    def require_active(self, client_id: MatrixClientId) -> None:
        if client_id in self.read().retired_ids:
            raise MatrixStorageError('retired')

    def reserve_id(self, registered_ids: Collection[MatrixClientId]) -> MatrixClientId:
        self.check(exclusive=True)
        state = self.read()
        unavailable = set(registered_ids) | set(state.reserved_ids) | set(state.retired_ids)
        with (
            _boundary(),
            _directory(self.layout.base_path / 'credential') as credentials,
            _directory(self.layout.base_path / 'crypto') as crypto,
        ):
            names = os.listdir(credentials)
            while True:
                client_id = parse_matrix_client_id(str(int.from_bytes(secrets.token_bytes(8))))
                if client_id in unavailable:
                    continue
                pattern = rf'\.{client_id}\.json\.([0-9a-f]{{32}}\.tmp|onboarding\.lock)'
                if (f'{client_id}.json' in names
                        or any(re.fullmatch(pattern, name) for name in names)):
                    continue
                try:
                    os.stat(client_id, dir_fd=crypto, follow_symlinks=False)
                except FileNotFoundError:
                    break
        following = MatrixLifecycleState(
            version=1,
            reserved_ids=(*state.reserved_ids, client_id), retired_ids=state.retired_ids,
            pending_deletions=state.pending_deletions,
        )
        with _boundary():
            publish_matrix_lifecycle(self, following, state)
        return client_id

    def begin_delete(self, binding: MatrixDeletionBinding) -> None:
        self.check(exclusive=True)
        state = self.read()
        if binding.root_path != str(self.layout.base_path):
            raise MatrixStorageError('binding')
        pending = next((item for item in state.pending_deletions
                        if item.client_id == binding.client_id), None)
        if pending is not None:
            if pending != binding:
                raise MatrixStorageError('binding')
            return
        self.require_active(binding.client_id)
        following = MatrixLifecycleState(
            version=1,
            reserved_ids=tuple(item for item in state.reserved_ids if item != binding.client_id),
            retired_ids=(*state.retired_ids, binding.client_id),
            pending_deletions=(*state.pending_deletions, binding),
        )
        with _boundary():
            publish_matrix_lifecycle(self, following, state)

    def finish_delete(self, client_id: MatrixClientId) -> None:
        """Acknowledge caller-completed cleanup; this method performs no external deletion."""
        self.check(exclusive=True)
        state = self.read()
        if not any(item.client_id == client_id for item in state.pending_deletions):
            raise MatrixStorageError('state')
        following = MatrixLifecycleState(
            version=1,
            reserved_ids=state.reserved_ids, retired_ids=state.retired_ids,
            pending_deletions=tuple(item for item in state.pending_deletions
                                    if item.client_id != client_id),
        )
        with _boundary():
            publish_matrix_lifecycle(self, following, state)

    def _initialize(self) -> None:
        self.check(exclusive=True)
        marker = os.pread(self._lock, 64, 0)
        if marker not in (b'', _ROOT_MARKER):
            raise MatrixStorageError('state')
        try:
            read_matrix_lifecycle(self)
        except FileNotFoundError:
            if marker:
                raise MatrixStorageError('state') from None
            for name in ('credential', 'crypto'):
                try:
                    with _directory(self.layout.base_path / name) as child:
                        if os.listdir(child):
                            raise MatrixStorageError('state')
                except FileNotFoundError:
                    continue
            publish_matrix_lifecycle(self, MatrixLifecycleState(
                version=1, reserved_ids=(), retired_ids=(), pending_deletions=(),
            ), None)
        for name in ('credential', 'crypto'):
            try:
                os.mkdir(name, 0o700, dir_fd=self.directory)
            except FileExistsError:
                continue
        self._check_children()
        if not marker:
            if os.pwrite(self._lock, _ROOT_MARKER, 0) != len(_ROOT_MARKER):
                raise MatrixStorageError('filesystem')
            os.fsync(self._lock)
        os.fsync(self.directory)

    def _check_children(self) -> None:
        for name in ('credential', 'crypto'):
            with _directory(self.layout.base_path / name):
                continue


def inspect_matrix_lifecycle(layout: MatrixStorageLayout) -> MatrixLifecycleState:
    selected = MatrixStorageLayout(Path(os.path.abspath(layout.base_path)))
    with (_boundary(), _directory(selected.base_path) as directory,
          private_file(directory, ROOT_LOCK_NAME) as lock):
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if os.pread(lock, 64, 0) != _ROOT_MARKER:
            raise MatrixStorageError('state')
        return MatrixRootLease(selected, directory, lock).read()


@contextmanager
def open_matrix_root(
    layout: MatrixStorageLayout, *, exclusive: bool = False,
) -> Iterator[MatrixRootLease]:
    """Acquire a nonblocking shared/exclusive gate; retain its inode permanently."""
    selected = MatrixStorageLayout(Path(os.path.abspath(layout.base_path)))
    with ExitStack() as stack:
        with _boundary():
            directory = stack.enter_context(_directory(selected.base_path))
            try:
                lock = os.open(ROOT_LOCK_NAME, FILE_FLAGS | os.O_RDWR, dir_fd=directory)
            except FileNotFoundError:
                try:
                    os.stat('.lifecycle.json', dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    lock = stack.enter_context(private_file(directory, ROOT_LOCK_NAME, create=True))
                else:
                    raise MatrixStorageError('state') from None
            else:
                stack.callback(os.close, lock)
                with private_file(directory, ROOT_LOCK_NAME) as validated:
                    if not os.path.samestat(os.fstat(lock), os.fstat(validated)):
                        raise MatrixStorageError('changed')
            fcntl.flock(lock, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            lease = MatrixRootLease(selected, directory, lock)
            lease._exclusive = exclusive
            try:
                marker = os.pread(lock, 64, 0)
                read_matrix_lifecycle(lease)
                lease._check_children()
                initialize = marker != _ROOT_MARKER
            except FileNotFoundError:
                initialize = True
            if initialize:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lease._exclusive = True
                lease._initialize()
                if not exclusive:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    lease._exclusive = False
            lease.check()
            lease.read()
        try:
            yield lease
        finally:
            lease._closed = True
