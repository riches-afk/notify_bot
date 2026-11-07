import asyncio
from unittest.mock import patch

from relay_engine.domain.delivery import DispatchSettings, TargetDispatchLimit
from relay_engine.domain.repository import ClaimQuery, DeliveryClaim
from tests.application.dispatcher_fixture import DispatcherFixture, dispatch_snapshot, turn


class DispatcherAdmissionTests(DispatcherFixture):
    async def test_claims_only_at_rate_boundaries_when_monotonic_starts_at_zero(self) -> None:
        """Given burst-one client and target rates; When time advances; Then no early claims."""
        await self.seed(2)
        repository, runtime = await self.resources(DispatchSettings(
            client_rate_limits={"alpha": 2},
            target_limits={"second": TargetDispatchLimit(rate_per_second=1)},
        ))
        dispatcher = self.dispatcher(repository, runtime)

        claims = [await dispatcher.run_once()]
        for instant in (0.499, 0.5, 0.999, 1.0):
            self.monotime = instant
            claims.append(await dispatcher.run_once())

        self.assertEqual(claims, [2, 0, 1, 0, 1])
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 4)

    async def test_preserves_rate_tokens_when_exact_claim_is_unavailable(self) -> None:
        """Given a raced candidate; When exact claiming loses; Then a later claim can start now."""
        await self.seed()
        repository, runtime = await self.resources(DispatchSettings(
            client_rate_limits={"alpha": 1, "beta": 1},
        ))
        dispatcher = self.dispatcher(repository, runtime)
        queries: list[ClaimQuery] = []

        async def unavailable(query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
            queries.append(query)
            return ()

        with patch.object(repository, "claim_due", unavailable):
            unavailable_count = await dispatcher.run_once()
        claimed = await dispatcher.run_once()

        self.assertEqual((unavailable_count, claimed), (0, 2))
        self.assertTrue(all(query.limit == 1 and query.delivery_ids is not None
                            and len(query.delivery_ids) == 1 for query in queries))
        self.assertEqual(dispatcher._admission.active_ids, ())

    async def test_starts_beyond_scan_limit_when_an_older_target_backlog_is_busy(self) -> None:
        """Given sixty older A rows; When A blocks; Then B drains while A keeps its slot."""
        await self.seed(60)
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE target_id='first'")
        repository, runtime = await self.resources(DispatchSettings(global_concurrency=2))
        dispatcher = self.dispatcher(repository, runtime)
        first, second = self.factory.clients
        first.gate = asyncio.Event()
        running = asyncio.create_task(dispatcher.run())
        try:
            for _ in range(60):
                await asyncio.wait_for(second.requests.get(), 10)
            self.assertEqual((len(first.sent), len(second.sent)), (1, 60))
            self.assertEqual((first.active, first.peak, second.peak), (1, 1, 1))
        finally:
            dispatcher.stop()
            first.gate.set()
            await asyncio.wait_for(running, 10)

    async def test_bounds_global_slots_when_targets_allow_more_concurrency(self) -> None:
        """Given many due rows; When global capacity fills; Then no extra claim or send begins."""
        await self.seed(5)
        repository, runtime = await self.resources(DispatchSettings(
            global_concurrency=2,
            target_limits={"first": TargetDispatchLimit(5), "second": TargetDispatchLimit(5)},
        ))
        dispatcher = self.dispatcher(repository, runtime)
        gate = asyncio.Event()
        for client in self.factory.clients:
            client.gate = gate
        scanned = asyncio.Event()

        async def wait(wake: asyncio.Event) -> None:
            scanned.set()
            await wake.wait()

        running = asyncio.create_task(dispatcher.run(wait=wait))
        try:
            await asyncio.wait_for(scanned.wait(), 5)
            await turn()
            self.assertEqual(sum(client.active for client in self.factory.clients), 2)
            self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 2)
        finally:
            dispatcher.stop()
            gate.set()
            await asyncio.wait_for(running, 5)

    async def test_bounds_client_slots_when_two_targets_share_one_client(self) -> None:
        """Given two parallel targets on alpha; When admission runs; Then client policy wins."""
        self.config = self.config.model_copy(update={"targets": tuple(
            target.model_copy(update={"client_id": "alpha"}) for target in self.config.targets
        )})
        self.snapshot = dispatch_snapshot(self.config)
        await self.seed(5)
        repository, runtime = await self.resources(DispatchSettings(
            target_limits={"first": TargetDispatchLimit(5), "second": TargetDispatchLimit(5)},
        ))
        dispatcher = self.dispatcher(repository, runtime)
        first = self.factory.clients[0]
        first.gate = asyncio.Event()
        scanned = asyncio.Event()

        async def wait(wake: asyncio.Event) -> None:
            scanned.set()
            await wake.wait()

        running = asyncio.create_task(dispatcher.run(wait=wait))
        try:
            await asyncio.wait_for(scanned.wait(), 5)
            await turn()
            self.assertEqual((first.active, first.peak), (2, 2))
            self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 2)
        finally:
            dispatcher.stop()
            first.gate.set()
            await asyncio.wait_for(running, 5)

    async def test_filters_rate_saturated_backlog_when_other_clients_are_eligible(self) -> None:
        """Given sixty older A rows; When A consumes its rate token; Then B still drains."""
        await self.seed(60)
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE target_id='first'")
        repository, runtime = await self.resources(DispatchSettings(
            client_rate_limits={"alpha": 1}, target_limits={"first": TargetDispatchLimit(60)},
        ))
        dispatcher = self.dispatcher(repository, runtime)

        claimed = await dispatcher.run_once(1000)

        self.assertEqual(claimed, 61)
        self.assertEqual([len(client.sent) for client in self.factory.clients], [1, 60])
        self.assertEqual(self.monotime, 0)
