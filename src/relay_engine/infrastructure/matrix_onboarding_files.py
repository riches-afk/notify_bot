import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE
from typing import Annotated, Final, assert_never
from uuid import uuid4

from pydantic import Field, TypeAdapter

from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
    MatrixOnboardingState,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
    require_onboarding_transition,
)
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, parent_directory, private_file

MAX_STATE_BYTES: Final = 65_536
_STATE: Final = TypeAdapter(Annotated[MatrixOnboardingState, Field(discriminator="phase")])


def _unique_fields(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for name, value in pairs:
        if name in result:
            raise MatrixOnboardingError("state")
        result[name] = value
    return result


def decode_onboarding_state(raw: bytes) -> MatrixOnboardingState:
    if len(raw) > MAX_STATE_BYTES:
        raise MatrixOnboardingError("state")
    try:
        json.loads(raw, object_pairs_hook=_unique_fields)
        return _STATE.validate_json(raw, strict=True)
    except (ValueError, UnicodeError, RecursionError):
        raise MatrixOnboardingError("state") from None


def encode_onboarding_state(state: MatrixOnboardingState) -> bytes:
    raw = state.model_dump_json().encode()
    validated = decode_onboarding_state(raw)
    if validated != state:
        raise MatrixOnboardingError("state")
    return raw


@contextmanager
def _filesystem_boundary() -> Iterator[None]:
    try:
        yield
    except BlockingIOError:
        raise MatrixOnboardingError("locked") from None
    except (OSError, RuntimeStateError, ValueError):
        raise MatrixOnboardingError("filesystem") from None


def _lock_name(path: Path) -> str:
    return f".{path.name}.onboarding.lock"


def _require_layout(path: Path, crypto: Path) -> None:
    if path.is_relative_to(crypto) or path.with_name(_lock_name(path)).is_relative_to(crypto):
        raise MatrixOnboardingError("binding")
    try:
        with parent_directory(crypto / "crypto.db") as parent:
            if S_IMODE(os.fstat(parent).st_mode) != 0o700:
                raise MatrixOnboardingError("filesystem")
    except FileNotFoundError:
        return


@contextmanager
def _directory(path: Path, *, create: bool = False) -> Iterator[int]:
    with parent_directory(path, create=create) as directory:
        if S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise MatrixOnboardingError("filesystem")
        yield directory


def _read(directory: int, path: Path) -> MatrixOnboardingState:
    with private_file(directory, path.name) as descriptor:
        length = os.fstat(descriptor).st_size
        if length > MAX_STATE_BYTES:
            raise MatrixOnboardingError("state")
        raw = bytearray()
        while len(raw) < length:
            chunk = os.read(descriptor, length - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) != length or os.fstat(descriptor).st_size != length:
            raise MatrixOnboardingError("state")
        return decode_onboarding_state(bytes(raw))


def read_matrix_onboarding_state(path: Path) -> MatrixOnboardingState:
    with _filesystem_boundary():
        selected = Path(os.path.abspath(path))
        with _directory(selected) as directory, private_file(directory, _lock_name(selected)):
            state = _read(directory, selected)
            _require_layout(selected, Path(state.crypto_store_path))
            return state


def read_matrix_credentials(path: Path) -> MatrixReady:
    state = read_matrix_onboarding_state(path)
    match state:
        case MatrixReady():
            return state
        case (MatrixLoginPending() | MatrixAuthenticated()
              | MatrixProvisioning() | MatrixVerifying()):
            raise MatrixOnboardingError("not_ready")
        case unreachable:
            assert_never(unreachable)


class MatrixOnboardingFiles:
    """Synchronous file ownership only; no SQLite transaction or provider operation is implied.

    Keep the context owned through physical SDK drain. No forks, noncooperating writers,
    or live path swaps are supported; the stable sibling lock is never removed or replaced.
    """

    def __init__(self, path: Path, crypto_store_path: Path) -> None:
        self._path = path
        self._crypto = crypto_store_path
        self._parent = -1
        self._lock = -1
        self._state: MatrixOnboardingState | None = None
        self._closed = True

    def _check(self) -> None:
        if self._closed:
            raise MatrixOnboardingError("filesystem")
        _require_layout(self._path, self._crypto)
        with _directory(self._path) as directory:
            if not os.path.samestat(os.fstat(directory), os.fstat(self._parent)):
                raise MatrixOnboardingError("filesystem")
            with private_file(directory, _lock_name(self._path)) as lock:
                if not os.path.samestat(os.fstat(lock), os.fstat(self._lock)):
                    raise MatrixOnboardingError("filesystem")

    def _read_optional(self) -> MatrixOnboardingState | None:
        try:
            state = _read(self._parent, self._path)
        except FileNotFoundError:
            return None
        if state.crypto_store_path != str(self._crypto):
            raise MatrixOnboardingError("binding")
        return state

    def read(self) -> MatrixOnboardingState | None:
        with _filesystem_boundary():
            self._check()
            current = self._read_optional()
            if current != self._state:
                raise MatrixOnboardingError("binding")
            return current

    def write(self, state: MatrixOnboardingState) -> None:
        require_onboarding_transition(self.read(), state)
        self._publish(state)

    def migrate_to_tofu(self) -> MatrixAuthenticated | MatrixProvisioning:
        previous = self.read()
        if previous is None or previous.schema_version != 1:
            raise MatrixOnboardingError("transition")
        match previous:
            case MatrixLoginPending():
                raise MatrixOnboardingError("state")
            case MatrixAuthenticated():
                following: MatrixAuthenticated | MatrixProvisioning = (
                    MatrixAuthenticated.model_validate({
                        **previous.model_dump(), "schema_version": 2,
                    })
                )
            case MatrixProvisioning() | MatrixVerifying() | MatrixReady():
                following = MatrixProvisioning.model_validate({
                    **previous.model_dump(), "schema_version": 2, "phase": "provisioning",
                })
            case unreachable:
                assert_never(unreachable)
        self._publish(following)
        return following

    def _publish(self, state: MatrixOnboardingState) -> None:
        with _filesystem_boundary():
            self.read()
            raw = encode_onboarding_state(state)
            if state.crypto_store_path != str(self._crypto):
                raise MatrixOnboardingError("binding")
            name = f".{self._path.name}.{uuid4().hex}.tmp"
            descriptor = os.open(
                name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600, dir_fd=self._parent,
            )
            pending = True
            try:
                with private_file(self._parent, name):
                    view = memoryview(raw)
                    while view:
                        written = os.write(descriptor, view)
                        if written == 0:
                            raise MatrixOnboardingError("filesystem")
                        view = view[written:]
                    os.fsync(descriptor)
                    self.read()
                    os.replace(name, self._path.name,
                               src_dir_fd=self._parent, dst_dir_fd=self._parent)
                    pending = False
                    self._state = state
                    os.fsync(self._parent)
            finally:
                os.close(descriptor)
                if pending:
                    os.unlink(name, dir_fd=self._parent)


@contextmanager
def open_matrix_onboarding(path: Path, crypto_store_path: Path) -> Iterator[MatrixOnboardingFiles]:
    with ExitStack() as locks, ExitStack() as directories:
        with _filesystem_boundary():
            selected = Path(os.path.abspath(path))
            crypto = Path(os.path.abspath(crypto_store_path))
            _require_layout(selected, crypto)
            store = MatrixOnboardingFiles(selected, crypto)
            store._parent = directories.enter_context(_directory(selected, create=True))
            store._state = store._read_optional()
            store._lock = locks.enter_context(
                private_file(store._parent, _lock_name(selected), create=store._state is None),
            )
            fcntl.flock(store._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.fsync(store._lock)
            os.fsync(store._parent)
            store._state = store._read_optional()
            store._closed = False
        try:
            yield store
        finally:
            store._closed = True
