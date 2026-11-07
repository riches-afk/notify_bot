import asyncio
from unittest.mock import patch

from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.errors import SendError
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from tests.application.dispatcher_fixture import DispatcherFixture


class DispatcherRecoveryTests(DispatcherFixture):
    async def test_recovers_periodically_when_another_delivery_remains_active(self) -> None:
        """Given active A and an expired crashed B; When scans continue; Then recover only B."""
        await self.seed()
        repository, runtime = await self.resources(DispatchSettings(scan_interval_seconds=0.005))
        candidates = await repository.list_due_candidates(CandidateQuery(self.now, 10))
        second = next(item for item in candidates if item.request.target_id == "second")
        await repository.claim_due(ClaimQuery(self.now, 100, 1, (second.request.delivery_id,)))
        dispatcher = self.dispatcher(repository, runtime)
        first_client, second_client = self.factory.clients
        first_client.gate = asyncio.Event()
        recovered = asyncio.Event()
        original = repository.recover_expired_claims

        async def recover(
            now_ms: int, *, limit: int = 1000, excluded_delivery_ids: tuple[str, ...] = (),
        ) -> int:
            count = await original(now_ms, limit=limit, excluded_delivery_ids=excluded_delivery_ids)
            if count:
                recovered.set()
            return count

        with patch.object(repository, "recover_expired_claims", recover):
            running = asyncio.create_task(dispatcher.run())
            try:
                await asyncio.wait_for(first_client.entered.wait(), 5)
                self.now += 121_000

                await asyncio.wait_for(recovered.wait(), 5)

                self.assertEqual(self.scalar("SELECT status FROM deliveries "
                                             "WHERE target_id='first'"), "sending")
                self.assertEqual(self.scalar("SELECT last_error_code FROM deliveries "
                                             "WHERE target_id='second'"), "lease_expired")
                self.now += 2000
                await asyncio.wait_for(second_client.entered.wait(), 5)
                self.assertEqual(len(first_client.sent), 1)
            finally:
                dispatcher.stop()
                first_client.gate.set()
                await asyncio.wait_for(running, 5)

    async def test_does_not_send_seventh_attempt_when_periodic_recovery_exhausts_six(self) -> None:
        """Given a sixth expired claim; When public dispatch recovers; Then die without sending."""
        await self.seed()
        repository, runtime = await self.resources()
        candidates = await repository.list_due_candidates(CandidateQuery(self.now, 10))
        first = next(item for item in candidates if item.request.target_id == "first")
        identity = (first.request.delivery_id,)
        for _ in range(5):
            claim = (await repository.claim_due(ClaimQuery(self.now, 100, 1, identity)))[0]
            await repository.finish_failure(claim, SendError("transient"))
            self.now += 100_000
        await repository.claim_due(ClaimQuery(self.now, 100, 1, identity))
        self.now += 100
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once()

        self.assertEqual(claimed, 1)
        self.assertEqual(len(self.factory.clients[0].sent), 0)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "dead")
        self.assertEqual(self.scalar("SELECT attempts FROM deliveries WHERE target_id='first'"), 6)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)
