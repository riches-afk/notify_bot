import sqlite3
from contextlib import closing
from hashlib import sha256
from itertools import product

from relay_engine.domain.errors import SendError
from relay_engine.domain.models import InboundMessage, TextContent
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_llm_delivery_data import (
    CHECKPOINT,
    COMPACT_REPLY,
    COMPACT_TEXT,
    IDENTITY,
    ORIGINAL_TEXT,
    PARENT_TITLE,
    SIGNATURE,
    election_page,
)
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_fixture import response
from tests.sources.polymarket_summary_fixture import assert_rich_content


class PolymarketLlmDeliveryRecoveryTests(PolymarketLlmDeliveryFixture):
    async def test_reuses_stored_text_when_pending_or_retry_work_restarts(self) -> None:
        # Given original or shortened text durably pending at each worker boundary.
        for stage, fallback in product(("event", "delivery", "retry"), (False, True)):
            with self.subTest(stage=stage, fallback=fallback):
                self.path = self.root / f"restart-{stage}-{fallback}.db"
                self.settings = SqliteSettings(self.path)
                self.service.error = None
                self.service.text = "{" if fallback else COMPACT_REPLY
                expected = ORIGINAL_TEXT if fallback else COMPACT_TEXT
                before = len(self.service.calls)
                async with self.scope(self.configure()) as session:
                    self.server.enqueue(response(election_page()))
                    await self.poll()
                    if stage != "event":
                        self.assertEqual(await session._router.run_once(), 1)
                    if stage == "retry":
                        self.clients.clients[-1].send_error = SendError("transient")
                        self.assertEqual(await session._dispatcher.run_once(), 1)
                    with closing(sqlite3.connect(self.path)) as connection:
                        payload, = connection.execute(
                            "SELECT payload_json FROM incoming_events",
                        ).fetchone()
                        delivery = connection.execute(
                            "SELECT id, content_json, status, attempts, next_attempt_at_ms "
                            "FROM deliveries",
                        ).fetchone()
                    content = assert_rich_content(
                        InboundMessage.model_validate_json(payload).content, expected,
                    )
                    if stage == "event":
                        self.assertIsNone(delivery)
                    else:
                        assert delivery is not None
                        self.assertEqual(delivery[2:4],
                                         ("retry", 1) if stage == "retry" else ("pending", 0))
                        self.now = max(self.now, delivery[4])
                self.service.error = RuntimeError("stored work must not invoke inference")
                self.summary_node = "alternate"
                # When a new native session routes or sends the existing durable work.
                async with self.scope(self.configure(), streaming=True) as session:
                    self.assertEqual(await session._router.run_once(), int(stage == "event"))
                    self.assertEqual(await session._dispatcher.run_once(), 1)
                    request = self.clients.clients[-1].requests.get_nowait()
                    self.assertEqual(await session.repository.get_checkpoint("feed"), CHECKPOINT)
                # Then event/delivery identities and bytes are reused with durable attempt history.
                self.assertEqual(request.content, content)
                self.assertEqual(len(self.service.calls), before + 1)
                with closing(sqlite3.connect(self.path)) as connection:
                    event = connection.execute(
                        "SELECT payload_json, external_id, status FROM incoming_events",
                    ).fetchone()
                    self.assertEqual(event, (payload, IDENTITY, "routed"))
                    final = connection.execute(
                        "SELECT id, content_json, status, attempts FROM deliveries",
                    ).fetchone()
                    assert final is not None
                    self.assertEqual(final[0], request.delivery_id)
                    self.assertEqual(TextContent.model_validate_json(final[1]),
                                     content)
                    self.assertEqual(final[2:], ("succeeded", 2 if stage == "retry" else 1))
                    if delivery is not None:
                        self.assertEqual(final[:2], delivery[:2])
                    self.assertEqual(connection.execute(
                        "SELECT attempt_no, outcome, finished_at_ms IS NOT NULL "
                        "FROM delivery_attempts ORDER BY attempt_no",
                    ).fetchall(), ([(1, "retry", 1), (2, "success", 1)] if stage == "retry"
                                   else [(1, "success", 1)]))
                self.assert_counts(1, 1)
                self.summary_node = "summary"

    async def test_suppresses_inference_when_same_ids_return_after_settings_change(self) -> None:
        # Given a committed compact or fallback baseline under debug=false.
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                self.path = self.root / f"suppression-{fallback}.db"
                self.settings = SqliteSettings(self.path)
                self.service.error = None
                self.service.text = "{" if fallback else COMPACT_REPLY
                before = len(self.service.calls)
                async with self.scope(self.configure()) as session:
                    self.server.enqueue(response(election_page()))
                    await self.poll()
                    request = await self.deliver(session)
                self.summary_node = "summary" if fallback else "alternate"
                self.summary_timeout = 0.5
                self.service.error = RuntimeError("same ordered IDs must suppress inference")
                changed = election_page()
                changed[0]["title"] = "changed title " * 1000
                # When changed settings and source wording meet the same durable signature.
                async with self.scope(self.configure(), streaming=True) as session:
                    self.server.enqueue(response(changed))
                    await self.poll()
                    self.assertEqual(await session._router.run_once(), 0)
                    self.assertEqual(await session._dispatcher.run_once(), 0)
                    checkpoint = await session.repository.get_checkpoint("feed")
                # Then the original occurrence remains the only event and only inference.
                self.assertEqual(checkpoint, CHECKPOINT)
                self.assertEqual(len(self.service.calls), before + 1)
                self.assertEqual(self.clients.clients[-1].sent, [])
                self.assert_durable(request, ORIGINAL_TEXT if fallback else COMPACT_TEXT,
                                    identity=IDENTITY)
                self.assert_counts(1, 1)

    async def test_emits_new_v1_ids_when_debug_overrides_content_window(self) -> None:
        # Given identical compact content and content-window dedup in one receipt bucket.
        self.debug_enabled = True
        self.content_window = True
        requests = []
        # When each native opener observes the same page across restart.
        for streaming in (False, True):
            async with self.scope(self.configure(), streaming=streaming) as session:
                self.server.enqueue(response(election_page()))
                await self.poll()
                requests.append(await self.deliver(session))
                checkpoint = await session.repository.get_checkpoint("feed")
        # Then debug retains external-ID dedup and advances revision despite identical text.
        self.assertEqual(checkpoint, {**CHECKPOINT, "revision": 2})
        self.assertEqual(len(self.service.calls), 2)
        for revision, request in enumerate(requests, 1):
            self.assert_durable(request, COMPACT_TEXT,
                                identity=f"polymarket-top10:v1:{revision}:{SIGNATURE}")
        self.assertNotEqual(requests[0].delivery_id, requests[1].delivery_id)
        self.assertNotEqual(requests[0].event_id, requests[1].event_id)
        self.assert_counts(2, 2)

    async def test_keeps_content_sensitive_dedup_when_non_debug_ordered_ids_change(self) -> None:
        # Given three distinct ordered-ID signatures inside one content-window receipt bucket.
        self.content_window = True
        parsed = self.configure()
        requests = []
        async with self.scope(parsed) as session:
            # When equal generated content repeats, followed by a different valid shortening.
            for index, identifier in enumerate(("election", "repeat", "changed")):
                page = election_page(identifier)
                if index == 2:
                    page[0]["title"] = PARENT_TITLE + " Updated"
                    self.service.text = COMPACT_REPLY.replace(
                        "2027 French presidential election winner", "2027 French election winner",
                    )
                self.server.enqueue(response(page))
                await self.poll()
                if index == 1:
                    self.assertEqual(await session._router.run_once(), 0)
                    self.assertEqual(await session._dispatcher.run_once(), 0)
                else:
                    requests.append(await self.deliver(session))
            checkpoint = await session.repository.get_checkpoint("feed")
        # Then equal text merges but changed generated content retains its third v1 occurrence.
        signature = sha256(b'["changed"]').hexdigest()
        self.assertEqual(checkpoint, {"version": 1, "revision": 3, "last_signature": signature})
        self.assertEqual(len(self.service.calls), 2)
        self.assert_durable(requests[0], COMPACT_TEXT, identity=IDENTITY)
        self.assert_durable(requests[1], COMPACT_TEXT.replace(
            "2027 French presidential election winner", "2027 French election winner",
        ), identity=f"polymarket-top10:v1:3:{signature}")
        self.assert_counts(2, 2)
