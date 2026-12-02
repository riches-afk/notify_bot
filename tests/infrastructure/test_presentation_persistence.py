from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import (
    DeliveryIntent,
    SendResult,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.repository import BatchCommit, CandidateQuery, ClaimQuery
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class PresentationPersistenceTests(IsolatedAsyncioTestCase):
    async def test_preserves_spans_when_intake_routing_and_delivery_retry_reopen(self) -> None:
        """Given presented text; When each durable stage reopens; Then claim the saved spans."""
        encoded = ('{"kind":"text","text":"Market\\nRead (https://example.com/event)",'
                   '"presentation":{"version":1,"spans":['
                   '{"text":"Market\\n","bold":true,"url":null},'
                   '{"text":"Read","bold":false,"url":"https://example.com/event"}]}}')

        observed = await self.round_trip(encoded)

        self.assertEqual(observed, (encoded, encoded, encoded))

    async def test_preserves_old_shape_when_text_only_delivery_retries_after_reopen(self) -> None:
        """Given legacy text-only JSON; When restarting and retrying; Then retain its old shape."""
        encoded = '{"kind":"text","text":"hello"}'

        observed = await self.round_trip(encoded)

        self.assertEqual(observed, (encoded, encoded, encoded))

    async def round_trip(self, encoded: str) -> tuple[str, str, str]:
        with TemporaryDirectory() as directory:
            settings = SqliteSettings(Path(directory) / "presentation.db")
            now = 1_800_000_000_123
            snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
            content = TextContent.model_validate_json(encoded)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=(SourceEvent(external_id="upstream", content=content),)),
                snapshot.config_hash, ExternalIdDedup(),
            )
            async with open_inbox(settings, clock=lambda: now) as intake:
                await intake.persist_snapshot(snapshot)
                self.assertEqual(await intake.commit_batch(commit), 1)

            async with open_routing_inbox(
                settings, retry_policy=RoutingRetryPolicy(), clock=lambda: now,
            ) as routing:
                message, = await routing.list_due_events(now, 10)
                routed = message.content.model_dump_json()
                await routing.complete_routing(message.id, (DeliveryIntent(
                    route_id="route", target_id="target", client_id="notices",
                    destination={"url_env": "TELEGRAM_APPRISE_URL"}, content=message.content,
                ),))

            async with open_delivery_inbox(
                settings, clock=lambda: now, jitter=lambda: 1.0,
            ) as delivery:
                candidate, = await delivery.list_due_candidates(CandidateQuery(now, 10))
                claim, = await delivery.claim_due(ClaimQuery(
                    now, 120_000, 1, (candidate.request.delivery_id,),
                ))
                claimed = claim.request.content.model_dump_json()
                self.assertEqual(claim.request, candidate.request)
                self.assertTrue(await delivery.finish_failure(claim, SendError("transient")))

            now += 2000
            async with open_delivery_inbox(settings, clock=lambda: now) as delivery:
                candidate, = await delivery.list_due_candidates(CandidateQuery(now, 10))
                retry, = await delivery.claim_due(ClaimQuery(
                    now, 120_000, 1, (candidate.request.delivery_id,),
                ))
                retried = retry.request.content.model_dump_json()
                self.assertEqual(retry.request, claim.request)
                self.assertEqual((retry.attempt_no, retry.cycle_attempt_no), (2, 2))
                self.assertTrue(await delivery.finish_success(retry, SendResult()))
            return routed, claimed, retried
