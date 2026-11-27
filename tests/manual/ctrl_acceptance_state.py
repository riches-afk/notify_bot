"""Cold SQLite observations and event-driven WAL progress observation."""

import ctypes
import json
import os
import select
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic


@dataclass(frozen=True, slots=True)
class InboxObservation:
    events: tuple[tuple[str, str, str, str, str, str], ...]
    statuses: tuple[tuple[str, str, int, int | None], ...]
    snapshots: tuple[tuple[str, str, int], ...]
    checkpoints: tuple[tuple[str, str, int], ...]
    deliveries: int
    dead_letters: int

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), sort_keys=True), encoding='utf-8')


def observe_inbox(database: Path) -> InboxObservation:
    """Read committed durable rows without creating, migrating, or settling work."""
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        connection.execute('PRAGMA query_only = ON')
        connection.execute('BEGIN')
        events = tuple(connection.execute('''SELECT id, source_id, external_id, dedup_key,
            payload_json, route_config_hash FROM incoming_events ORDER BY id'''))
        statuses = tuple(connection.execute('''SELECT id, status, route_attempts, routed_at_ms
            FROM incoming_events ORDER BY id'''))
        snapshots = tuple(connection.execute('''SELECT config_hash, rules_json, created_at_ms
            FROM routing_snapshots ORDER BY config_hash'''))
        checkpoints = tuple(connection.execute('''SELECT source_id, checkpoint_json, updated_at_ms
            FROM source_state ORDER BY source_id'''))
        deliveries: int = connection.execute('SELECT count(*) FROM deliveries').fetchone()[0]
        dead_letters: int = connection.execute('SELECT count(*) FROM dead_letters').fetchone()[0]
        return InboxObservation(events, statuses, snapshots, checkpoints, deliveries, dead_letters)


@dataclass(frozen=True, slots=True)
class InboxChanges:
    descriptor: int
    database: Path

    def routed(self, event_id: str, timeout: float = 10) -> InboxObservation:
        deadline = monotonic() + timeout
        while True:
            observed = observe_inbox(self.database)
            if (len(observed.statuses) == 1 and observed.statuses[0][0:3] ==
                    (event_id, 'routed', 0) and observed.statuses[0][3] is not None):
                return observed
            remaining = deadline - monotonic()
            if remaining <= 0 or not select.select([self.descriptor], [], [], remaining)[0]:
                observed.save(self.database.parent.parent / 'progress-timeout.json')
                raise AssertionError(f'Persisted work did not route: {observed.statuses!r}')
            os.read(self.descriptor, 65536)


@contextmanager
def inbox_changes(database: Path) -> Iterator[InboxChanges]:
    """Subscribe before replacement launch; WAL writes wake independent cold reads."""
    library = ctypes.CDLL(None, use_errno=True)
    initialize = library.inotify_init1
    initialize.argtypes = (ctypes.c_int,)
    initialize.restype = ctypes.c_int
    add_watch = library.inotify_add_watch
    add_watch.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    add_watch.restype = ctypes.c_int
    descriptor = initialize(os.O_CLOEXEC | os.O_NONBLOCK)
    if descriptor < 0:
        raise OSError(ctypes.get_errno(), 'acceptance observation initialization failed')
    try:
        if add_watch(descriptor, os.fsencode(database.parent), 0x2 | 0x100) < 0:
            raise OSError(ctypes.get_errno(), 'acceptance WAL subscription failed')
        yield InboxChanges(descriptor, database)
    finally:
        os.close(descriptor)
