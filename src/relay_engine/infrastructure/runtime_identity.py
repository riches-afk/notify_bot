import os
from pathlib import Path
from uuid import UUID

from relay_engine.domain.runtime_status import FileIdentity, ProcessIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_codec import physical_io
from relay_engine.infrastructure.runtime_files import database_at, parent_directory


def start_ticks(raw: bytes, pid: int, *, include_exited: bool = False) -> int:
    """Parse Linux birth ticks; exited tasks are accepted only for physical-exit observation."""
    opening, closing = raw.find(b'('), raw.rfind(b')')
    fields = raw[closing + 1:].split()
    if (opening < 0 or closing <= opening or raw[:opening] != f'{pid} '.encode()
            or raw[closing + 1:closing + 2] != b' '
            or len(fields) < 20 or fields[0] not in tuple(
                bytes([state]) for state in (b'RSDTtWKPIZXx' if include_exited else b'RSDTtWKPI'))
            or not fields[19].isdigit()
            or any(not field.removeprefix(b'-').isdigit() for field in fields[1:19])):
        raise RuntimeStateError('identity')
    try:
        return int(fields[19])
    except ValueError:
        raise RuntimeStateError('identity') from None


def _stat_ticks(pid: int) -> int:
    with Path(f'/proc/{pid}/stat').open('rb') as stream:
        return start_ticks(stream.read(4096), pid)


def process_identity(pid: int) -> ProcessIdentity:
    """Observe public Linux provenance, not an adversarial PID-reuse proof or a process handle."""
    try:
        before = _stat_ticks(pid)
        with Path('/proc/sys/kernel/random/boot_id').open('r', encoding='ascii') as stream:
            boot = stream.read(128).strip()
        if str(UUID(boot)) != boot:
            raise RuntimeStateError('identity')
        namespaces = tuple(os.stat(f'/proc/{pid}/ns/{name}') for name in ('pid', 'time'))
        if _stat_ticks(pid) != before:
            raise RuntimeStateError('identity')
        return ProcessIdentity(boot, pid, before, *(FileIdentity(item.st_dev, item.st_ino)
                                                  for item in namespaces))
    except (OSError, ValueError):
        raise RuntimeStateError('identity') from None


def same_live_process(expected: ProcessIdentity) -> bool:
    own = process_identity(os.getpid())
    return (expected.boot_id == own.boot_id
            and expected.pid_namespace == own.pid_namespace
            and expected.time_namespace == own.time_namespace
            and process_identity(expected.pid) == expected)


async def database_identity(database: Path) -> FileIdentity:
    """Observe an existing regular single-link DB without opening SQLite or creating files."""
    def probe() -> FileIdentity:
        try:
            with parent_directory(database) as parent:
                return database_at(parent, database.name)
        except (OSError, RuntimeStateError, ValueError):
            raise RuntimeStateError('identity') from None

    return await physical_io(probe)
