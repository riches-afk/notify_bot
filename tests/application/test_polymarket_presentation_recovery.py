import sqlite3
from contextlib import closing

from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import InboundMessage, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_llm_delivery_data import CHECKPOINT, IDENTITY
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture


class PolymarketHistoricalPresentationRecoveryTests(PolymarketLlmDeliveryFixture):
    async def test_preserves_historical_text_when_pending_or_retry_work_restarts(self) -> None:
        # Given historical text-only content committed through the real durable inbox port.
        historical = TextContent(text="Polymarket Top 10 by 24h volume\n1. Original stored title")
        self.service.error = RuntimeError("historical pending work must not invoke inference")
        for stage in ("event", "delivery", "retry"):
            with self.subTest(stage=stage):
                self.path = self.root / f"historical-{stage}.db"
                self.settings = SqliteSettings(self.path)
                parsed = self.configure()
                async with self.scope(parsed) as session:
                    commit = BatchCommit("feed", SourceBatch(
                        events=(SourceEvent(external_id=IDENTITY, content=historical),),
                        has_checkpoint=True, checkpoint=CHECKPOINT,
                    ), parsed.snapshot.config_hash, ExternalIdDedup())
                    self.assertEqual(await session.repository.commit_batch(commit), 1)
                    if stage != "event":
                        self.assertEqual(await session._router.run_once(), 1)
                    if stage == "retry":
                        self.clients.clients[-1].send_error = SendError("transient")
                        self.assertEqual(await session._dispatcher.run_once(), 1)
                    with closing(sqlite3.connect(self.path)) as connection:
                        payload, = connection.execute(
                            "SELECT payload_json FROM incoming_events",
                        ).fetchone()
                        pending = connection.execute(
                            "SELECT content_json, next_attempt_at_ms FROM deliveries",
                        ).fetchone()
                    if pending is not None:
                        self.now = max(self.now, pending[1])
                # When a new native session routes and sends the stored work.
                async with self.scope(self.configure(), streaming=True) as session:
                    self.assertEqual(await session._router.run_once(), int(stage == "event"))
                    self.assertEqual(await session._dispatcher.run_once(), 1)
                    request = self.clients.clients[-1].requests.get_nowait()
                    self.assertEqual(await session.repository.get_checkpoint("feed"), CHECKPOINT)
                # Then original bytes remain text-only with no new inference or rewritten event.
                self.assertEqual(request.content, historical)
                self.assertEqual(self.service.calls, [])
                with closing(sqlite3.connect(self.path)) as connection:
                    stored, = connection.execute(
                        "SELECT payload_json FROM incoming_events",
                    ).fetchone()
                    final, status, attempts = connection.execute(
                        "SELECT content_json, status, attempts FROM deliveries",
                    ).fetchone()
                self.assertEqual(stored, payload)
                self.assertEqual(InboundMessage.model_validate_json(stored).content, historical)
                self.assertEqual(TextContent.model_validate_json(final), historical)
                self.assertNotIn('"presentation"', final)
                self.assertEqual((status, attempts), ("succeeded", 2 if stage == "retry" else 1))
                if pending is not None:
                    self.assertEqual(final, pending[0])
