"""Owned synthetic workspaces and public durable intake for controller acceptance."""

import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Final

from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, RoutingSnapshot
from relay_engine.domain.models import InboundMessage, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox

ROOT: Final = Path(__file__).resolve().parents[2]
SOURCE: Final = 'ctrl-t8-archived-source'
EXTERNAL_ID: Final = 'ctrl-t8-persisted-event'
CHECKPOINT: Final = '{"cursor":"ctrl-t8-explicit-cursor","revision":7}'


@contextmanager
def acceptance_workspace() -> Iterator[Path]:
    """Retain synthetic evidence only when the caller explicitly selects a parent."""
    retained = os.environ.get('CTRL_T8_EVIDENCE')
    parent = Path(retained) if retained else ROOT / 'runtime'
    with ExitStack() as stack:
        if retained:
            directory = mkdtemp(prefix='ctrl-t8-acceptance-', dir=parent)
        else:
            directory = stack.enter_context(TemporaryDirectory(
                prefix='ctrl-t8-acceptance-', dir=parent,
            ))
        workspace = Path(directory).resolve()
        (workspace / 'runtime').mkdir(mode=0o700)
        yield workspace


@dataclass(frozen=True, slots=True)
class PendingWork:
    message: InboundMessage
    snapshot: RoutingSnapshot


async def persist_pending(database: Path) -> PendingWork:
    """Commit explicit fixture intake while the old Runtime is physically finalizing."""
    snapshot = parse_configuration(
        f'''schema_version: 1
sources:
  - id: {SOURCE}
    plugin: http_json_poll
    enabled: false
    options:
      url: https://fixture.invalid/events
      external_id_path: id
      content_path: body
      content_kind: text
''', builtin_registry(), {},
    ).snapshot
    async with open_inbox(SqliteSettings(database), clock=lambda: 1_000) as repository:
        await repository.persist_snapshot(snapshot)
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            SOURCE, SourceBatch(
                events=(SourceEvent(external_id=EXTERNAL_ID,
                                    content=TextContent(text='durable controller acceptance')),),
                has_checkpoint=True,
                checkpoint={'cursor': 'ctrl-t8-explicit-cursor', 'revision': 7},
            ), snapshot.config_hash, ExternalIdDedup(),
        )
        assert await repository.commit_batch(commit) == 1
        message, = await repository.list_due_events(4_000_000_000_000, 10)
        return PendingWork(message, snapshot)
