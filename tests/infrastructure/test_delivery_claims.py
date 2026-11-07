import asyncio

from relay_engine.domain.models import DeliveryRequest
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from tests.infrastructure.delivery_fixture import DeliveryFixture, intent


class DeliveryClaimTests(DeliveryFixture):
    async def test_commits_claim_and_history_when_pending_delivery_is_due(self) -> None:
        """Given pending work; When claiming one; Then commit ownership and started history."""
        claims = await self.repository.claim_due(ClaimQuery(self.now, 120_000, 1))

        self.assertEqual(len(claims), 1)
        claim, = claims
        self.assertEqual((claim.attempt_no, claim.cycle_attempt_no), (1, 1))
        self.assertEqual(self.rows("""SELECT status, attempts, claim_token, lease_until_ms
            FROM deliveries WHERE status = 'sending'"""),
            (("sending", 1, claim.claim_token, self.now + 120_000),))
        self.assertEqual(self.rows("""SELECT delivery_id, attempt_no, claim_token,
            started_at_ms, finished_at_ms, outcome FROM delivery_attempts"""),
            ((claim.request.delivery_id, 1, claim.claim_token, self.now, None, "started"),))

    async def test_never_duplicates_ownership_when_two_connections_contend(self) -> None:
        """Given two contenders; When both claim due work; Then every delivery is owned once."""
        other = await self.open_repository()

        first, second = await asyncio.gather(
            self.repository.claim_due(ClaimQuery(self.now, 120_000, 1000)),
            other.claim_due(ClaimQuery(self.now, 120_000, 1000)),
        )

        claims = first + second
        self.assertEqual(len(claims), 2)
        self.assertEqual(len({item.request.delivery_id for item in claims}), 2)
        self.assertEqual(len({item.claim_token for item in claims}), 2)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 2)

    async def test_claims_only_exact_ids_when_some_admitted_ids_are_missing(self) -> None:
        """Given an exact admission list; When claiming; Then never fill with unrelated work."""
        candidate = await self.candidate("second")

        claims = await self.repository.claim_due(ClaimQuery(
            self.now, 100, 10, ("missing", candidate.request.delivery_id),
        ))

        self.assertEqual(tuple(item.request.target_id for item in claims), ("second",))
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='pending'"), 1)

    async def test_uses_query_time_when_clock_differs_from_claim_time(self) -> None:
        """Given a skewed injected clock; When claiming; Then use the query's lease start."""
        query_time = self.now
        self.now += 50_000

        claim, = await self.repository.claim_due(ClaimQuery(query_time, 12_345, 1))

        self.assertEqual(self.rows("""SELECT started_at_ms FROM delivery_attempts"""),
                         ((query_time,),))
        self.assertEqual(self.scalar(
            "SELECT lease_until_ms FROM deliveries WHERE status='sending'"), query_time + 12_345)
        self.assertEqual(set(DeliveryRequest.model_fields), {
            "delivery_id", "event_id", "route_id", "target_id", "destination", "content",
        })
        self.assertEqual(claim.config_hash, self.snapshot.config_hash)

    async def test_excludes_before_limit_when_busy_clients_hide_later_work(self) -> None:
        """Given more than fifty busy rows; When filtering clients; Then admit later free work."""
        await self.seed(tuple(intent(f"busy-{index}", "unknown-client") for index in range(60)),
                        "many-clients")
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE client_id='unknown-client'")
        before = self.state()

        candidates = await self.repository.list_due_candidates(CandidateQuery(
            self.now, 1, excluded_client_ids=("unknown-client",),
        ))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].client_id, "notices")
        self.assertEqual(self.state(), before)

    async def test_excludes_before_limit_when_busy_targets_hide_later_work(self) -> None:
        """Given many deliveries for a busy target; When filtering; Then admit a free target."""
        await self.seed(tuple(intent("busy").model_copy(update={"route_id": f"route-{index}"})
                              for index in range(60)), "many-targets")
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} WHERE target_id='busy'")

        candidates = await self.repository.list_due_candidates(CandidateQuery(
            self.now, 1, excluded_target_ids=("busy",),
        ))

        self.assertEqual(len(candidates), 1)
        self.assertIn(candidates[0].request.target_id, ("first", "second"))

    async def test_excludes_before_limit_when_delivery_ids_are_already_active(self) -> None:
        """Given many active IDs; When scanning candidates; Then exclude them before limiting."""
        await self.seed(tuple(intent(f"busy-{index}") for index in range(60)), "many-ids")
        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))
        excluded = tuple(item.request.delivery_id for item in candidates
                         if item.request.target_id != "second")

        admitted = await self.repository.list_due_candidates(CandidateQuery(
            self.now, 1, excluded_delivery_ids=excluded,
        ))

        self.assertEqual(tuple(item.request.target_id for item in admitted), ("second",))

    async def test_retains_unknown_client_metadata_when_listing_historical_work(self) -> None:
        """Given an unavailable historical client; When scanning; Then return it for preflight."""
        self.sql("UPDATE deliveries SET client_id='uninstalled-client' WHERE target_id='first'")

        candidate = await self.candidate()

        self.assertEqual(candidate.client_id, "uninstalled-client")
        self.assertEqual(candidate.config_hash, self.snapshot.config_hash)
        self.assertEqual(candidate.request.destination["url_env"], "TELEGRAM_APPRISE_URL")

    async def test_orders_due_work_when_timestamps_differ(self) -> None:
        """Given differently due rows; When scanning and claiming; Then use due/create/id order."""
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now - 1} "
                 "WHERE target_id='second'")

        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 10))
        claims = await self.repository.claim_due(ClaimQuery(self.now, 100, 10))

        self.assertEqual(tuple(item.request.target_id for item in candidates), ("second", "first"))
        self.assertEqual(tuple(item.request.target_id for item in claims), ("second", "first"))
