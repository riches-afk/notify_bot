import asyncio
from dataclasses import replace
from unittest.mock import Mock, patch

from relay_engine.application.delivery import open_delivery
from relay_engine.application.delivery_admission import DeliveryAdmission
from relay_engine.application.delivery_jobs import DeliveryJobs
from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.domain.models import DeliveryRequest, SendResult, TextContent
from relay_engine.domain.repository import CandidateQuery, ClaimQuery, DeliveryClaim
from tests.application.delivery_diagnostic_fixture import DeliveryDiagnosticFixture
from tests.application.dispatcher_fixture import DispatchClient, UnusedSecrets, dispatch_snapshot


class DeliveryDiagnosticPrivacyTests(DeliveryDiagnosticFixture):
    async def test_skips_diagnostic_work_when_debug_is_disabled(self) -> None:
        """Given disabled DEBUG; When Jobs sends; Then no diagnostic clock or detail is touched."""
        await self.seed()
        repository, runtime = await self.resources()
        admission = DeliveryAdmission(runtime, lambda: self.monotime)
        candidate = (await repository.list_due_candidates(CandidateQuery(self.now, 1)))[0]
        claim = (await repository.claim_due(ClaimQuery(self.now, 120_000, 1,
                  (candidate.request.delivery_id,))))[0]
        admission.reserve(candidate)
        clock = Mock(side_effect=AssertionError("disabled diagnostic clock"))
        jobs = DeliveryJobs(repository, admission, asyncio.Event(),
                            diagnostics=NullDiagnostics(), monotonic=clock)

        with patch("relay_engine.domain.diagnostics.DeliveryDetail.__post_init__",
                   side_effect=AssertionError("disabled detail construction")):
            jobs.start(claim, runtime.clients[claim.client_id])
            await asyncio.gather(*jobs.tasks)
            await jobs.reap()

        clock.assert_not_called()
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='succeeded'"), 1)

    async def test_omits_long_ids_and_private_fields_when_debug_is_enabled(self) -> None:
        """Given long IDs and private data; When sending; Then emit only closed facts."""
        identity = "x" * 65
        self.config = self.config.model_copy(update={
            "targets": tuple(target.model_copy(update={"id": identity + str(index)})
                             for index, target in enumerate(self.config.targets)),
            "routes": (self.config.routes[0].model_copy(update={
                "id": identity, "target_ids": (identity + "0", identity + "1"),
            }),),
        })
        self.snapshot = dispatch_snapshot(self.config)
        await self.seed()
        self.sql(f"UPDATE deliveries SET id='{identity}' WHERE target_id='{identity}0'")
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1_000_000} "
                 f"WHERE target_id='{identity}1'")
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)
        original = repository.claim_due
        private = "https://private.invalid/token-credential-payload"

        async def claims(query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
            found = await original(query)
            return tuple(replace(claim, request=claim.request.model_copy(update={
                "event_id": identity,
                "destination": {"url": private}, "content": TextContent(text=private),
            })) for claim in found)

        async def send(client: DispatchClient, request: DeliveryRequest) -> SendResult:
            return SendResult(remote_message_id=private, metadata={"private": private})

        with (patch.object(repository, "claim_due", claims),
              patch.object(DispatchClient, "send", send)):
            await dispatcher.run_once(1)

        records = self.diagnostics.drain_records()
        self.assertTrue(records)
        self.assertNotIn(private, repr(records))
        self.assertNotIn(identity, repr(records))
        self.assertTrue(all(record.correlation.route_id is None
                            and record.correlation.target_id is None for record in records))
        self.assertEqual(self.diagnostics.dropped, 0)

    async def test_passes_observer_when_explicit_delivery_scope_runs(self) -> None:
        """Given the public delivery opener; When explicitly run; Then forward the observer only."""
        await self.seed()

        async with open_delivery(
            self.settings, config=self.config, secrets=UnusedSecrets(), registry=self.registry,
            clock=lambda: self.now, diagnostics=self.diagnostics,
        ) as session:
            self.assertEqual(self.diagnostics.drain_records(), ())
            await session.dispatcher.run_once(1)

        self.assertEqual([record.detail.outcome for record in self.records("settle")],
                         ["started", "succeeded"])
