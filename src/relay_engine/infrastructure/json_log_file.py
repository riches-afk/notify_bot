import os
from pathlib import Path
from stat import S_ISREG
from typing import Final, TextIO

from relay_engine.domain.errors import ConfigurationError

_FLAGS: Final = (os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                 | os.O_NONBLOCK | os.O_CLOEXEC)


def open_log_file(path: str, database: Path | None) -> TextIO:
    """Open append-only JSONL without following unsafe endpoints or touching runtime artifacts."""
    try:
        selected = Path(path)
        protected: tuple[Path, ...] = ()
        if database is not None:
            selected_database = database.resolve()
            sidecar = selected_database.parent / f".{selected_database.name}.runtime"
            protected = (selected_database,
                         *(selected_database.with_name(selected_database.name + suffix)
                           for suffix in ("-wal", "-shm", "-journal")),
                         sidecar / "owner.lock", sidecar / "snapshot.json")
            resolved = selected.resolve()
            if resolved in protected or resolved.is_relative_to(sidecar):
                raise ConfigurationError("engine.log_file", "cannot open log file")
        try:
            endpoint = selected.lstat()
        except FileNotFoundError:
            endpoint = None
        if endpoint is not None and (not S_ISREG(endpoint.st_mode) or endpoint.st_nlink != 1):
            raise ConfigurationError("engine.log_file", "cannot open log file")
        descriptor = os.open(selected, _FLAGS, 0o600)
        stream: TextIO | None = None
        try:
            opened = os.fstat(descriptor)
            if (not S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or not os.path.samestat(opened, selected.lstat())):
                raise ConfigurationError("engine.log_file", "cannot open log file")
            for artifact in protected:
                try:
                    identity = artifact.stat()
                except FileNotFoundError:
                    continue
                if os.path.samestat(opened, identity):
                    raise ConfigurationError("engine.log_file", "cannot open log file")
            stream = os.fdopen(descriptor, "a", encoding="utf-8")
            return stream
        finally:
            if stream is None:
                os.close(descriptor)
    except (OSError, UnicodeError):
        raise ConfigurationError("engine.log_file", "cannot open log file") from None
