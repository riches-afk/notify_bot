from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.source import PollingSource
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from tests.infrastructure.inbox_fixture import event
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ReplaySource:
    def __init__(self) -> None:
        self.checkpoints: list[JsonValue] = []

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        self.checkpoints.append(checkpoint)
        return SourceBatch(events=(event(), event()), has_checkpoint=True, checkpoint="saved")

    async def aclose(self) -> None:
        return None


class InboxReplayTests(IsolatedAsyncioTestCase):
    async def test_recovers_one_event_when_fake_source_replays_after_reopen(self) -> None:
        """Given an at-least-once source; When replaying across restart; Then keep one event."""
        source = ReplaySource()
        poller: PollingSource = source
        snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        with TemporaryDirectory() as directory:
            settings = SqliteSettings(Path(directory) / "relay.db")
            counts = []
            for _ in range(2):
                async with open_inbox(settings, clock=lambda: 1234) as repository:
                    await repository.persist_snapshot(snapshot)
                    batch = await poller.fetch(await repository.get_checkpoint("feed"))
                    commit: BatchCommit[DedupPolicy] = BatchCommit(
                        "feed", batch, snapshot.config_hash, ExternalIdDedup()
                    )

                    counts.append(await repository.commit_batch(commit))

                    messages = await repository.list_due_events(1234, 10)
                    self.assertEqual(len(messages), 1)
                    self.assertEqual(messages[0].content, event().content)
                    self.assertEqual(await repository.get_checkpoint("feed"), "saved")
        await source.aclose()
        self.assertEqual(counts, [1, 0])
        self.assertEqual(source.checkpoints, [None, "saved"])
