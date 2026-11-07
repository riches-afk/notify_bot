import asyncio
from dataclasses import replace

from relay_engine.domain.dlq import DeliveryRequeueContext, RoutingRequeueContext
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqRequeueTests(DlqFixture):
    async def test_resets_cycle_when_delivery_is_requeued_without_replacing_history(self) -> None:
        """Given dead delivery/history; When requeued; Then preserve identity/history/sibling."""
        original = self.rows("""SELECT id, event_id, route_id, target_id, client_id,
            destination_json, content_json, created_at_ms FROM deliveries WHERE id = 'failed'""")
        history = self.rows("SELECT * FROM delivery_attempts")
        sibling = self.rows("SELECT * FROM deliveries WHERE id = 'sibling'")
        async with open_dlq_admin(self.settings, clock=lambda: self.now) as admin:

            result = await admin.requeue(self.delivery_request)

        self.assertEqual(result, "requeued")
        self.assertEqual(self.rows("""SELECT id, event_id, route_id, target_id, client_id,
            destination_json, content_json, created_at_ms FROM deliveries WHERE id = 'failed'"""),
                         original)
        self.assertEqual(self.rows("SELECT * FROM delivery_attempts"), history)
        self.assertEqual(self.rows("SELECT * FROM deliveries WHERE id = 'sibling'"), sibling)
        self.assertEqual(self.rows("""SELECT status, attempts, next_attempt_at_ms,
            lease_until_ms, claim_token, remote_message_id, last_error_code, last_error_summary,
            completed_at_ms, updated_at_ms FROM deliveries WHERE id = 'failed'"""),
                         (("pending", 0, self.now, None, None, None, None, None, None, self.now),))
        self.assertEqual(self.rows("""SELECT state, requeued_at_ms, requeue_count
            FROM dead_letters WHERE id = 'delivery-letter'"""), (("requeued", self.now, 1),))
        self.assertEqual(self.rows("SELECT max(attempt_no) + 1 FROM delivery_attempts"), ((7,),))

    async def test_preserves_deliveries_when_routing_origin_is_requeued(self) -> None:
        """Given routing death and sibling tasks; When requeued; Then reset routing only."""
        deliveries = self.rows("SELECT * FROM deliveries")
        immutable = self.rows("""SELECT id, payload_json, route_config_hash FROM incoming_events
            WHERE status = 'dead'""")
        checkpoint = await self.repository.get_checkpoint("feed")
        async with open_dlq_admin(self.settings, clock=lambda: self.now) as admin:

            result = await admin.requeue(self.routing_request)

        self.assertEqual(result, "requeued")
        self.assertEqual(self.rows("SELECT * FROM deliveries"), deliveries)
        self.assertEqual(self.rows("""SELECT id, payload_json, route_config_hash
            FROM incoming_events
            WHERE id IN (SELECT origin_id FROM dead_letters WHERE origin_kind = 'routing')"""),
                         immutable)
        self.assertEqual(await self.repository.get_checkpoint("feed"), checkpoint)
        self.assertEqual(self.rows("""SELECT status, route_attempts, route_next_attempt_at_ms,
            last_error_code, last_error_summary, routed_at_ms FROM incoming_events
            WHERE id IN (SELECT origin_id FROM dead_letters WHERE origin_kind = 'routing')"""),
                         (("pending", 0, self.now, None, None, None),))

    async def test_conflicts_when_kind_identity_hash_or_origin_status_changed(self) -> None:
        """Given stale CAS inputs; When requeuing; Then leave both origin and audit untouched."""
        async with open_dlq_admin(self.settings, clock=lambda: self.now) as admin:
            for request in (self.delivery_request, self.routing_request):
                for stale in (
                    replace(request, origin_kind=(
                        "routing" if request.origin_kind == "delivery" else "delivery"
                    )), replace(request, origin_id="other"), replace(request, config_hash="f" * 64),
                ):
                    before = (self.rows("SELECT * FROM dead_letters"),
                              self.rows("SELECT * FROM deliveries"),
                              self.rows("SELECT * FROM incoming_events"))

                    with self.subTest(request=stale):
                        self.assertEqual(await admin.requeue(stale), "conflict")

                    self.assertEqual((self.rows("SELECT * FROM dead_letters"),
                                      self.rows("SELECT * FROM deliveries"),
                                      self.rows("SELECT * FROM incoming_events")), before)
            self.sql("UPDATE deliveries SET status = 'sending' WHERE id = 'failed'")
            self.assertEqual(await admin.requeue(self.delivery_request), "conflict")

    async def test_returns_not_found_when_dead_letter_does_not_exist(self) -> None:
        """Given no audit record; When requeuing; Then return not_found without mutation."""
        async with open_dlq_admin(self.settings) as admin:
            result = await admin.requeue(replace(self.delivery_request, dead_letter_id="missing"))

        self.assertEqual(result, "not_found")

    async def test_keeps_old_id_noop_when_origin_dies_again_under_new_audit_id(self) -> None:
        """Given old IDs and new deaths; When retrying old IDs; Then never release again."""
        async with open_dlq_admin(self.settings, clock=lambda: self.now) as admin:
            for request in (self.delivery_request, self.routing_request):
                await admin.requeue(request)
            self.sql("""UPDATE deliveries SET status = 'dead' WHERE id = 'failed';
                UPDATE incoming_events SET status = 'dead';
                INSERT INTO dead_letters SELECT id || '-new', origin_kind, origin_id,
                    reason_code, error_summary, created_at_ms, NULL, 0, 'open'
                    FROM dead_letters;""")
            origins = self.rows("SELECT * FROM deliveries")
            events = self.rows("SELECT * FROM incoming_events")
            letters = self.rows("SELECT * FROM dead_letters")

            results = [await admin.requeue(replace(request, config_hash="f" * 64,
                                                   origin_id="stale-origin"))
                       for request in (self.delivery_request, self.routing_request)]

        self.assertEqual(results, ["already_requeued", "already_requeued"])
        self.assertEqual(self.rows("SELECT * FROM deliveries"), origins)
        self.assertEqual(self.rows("SELECT * FROM incoming_events"), events)
        self.assertEqual(self.rows("SELECT * FROM dead_letters"), letters)

    async def test_serializes_admins_when_same_open_letter_is_requeued_concurrently(self) -> None:
        """Given two independent admins; When racing requeue; Then exactly one audit changes."""
        async with (open_dlq_admin(self.settings, clock=lambda: self.now) as first,
                    open_dlq_admin(self.settings, clock=lambda: self.now) as second):

            results = await asyncio.gather(first.requeue(self.delivery_request),
                                           second.requeue(self.delivery_request))

        self.assertCountEqual(results, ["requeued", "already_requeued"])
        self.assertEqual(self.rows("""SELECT requeue_count FROM dead_letters
            WHERE id = 'delivery-letter'"""), ((1,),))

    async def test_rolls_back_origin_when_audit_update_fails(self) -> None:
        """Given a failing audit trigger; When either origin requeues; Then rollback both writes."""
        self.sql("""CREATE TRIGGER fail_audit BEFORE UPDATE ON dead_letters
            BEGIN SELECT RAISE(ABORT, 'private-error'); END;""")
        before = (self.rows("SELECT * FROM incoming_events"), self.rows("SELECT * FROM deliveries"),
                  self.rows("SELECT * FROM dead_letters"))
        async with open_dlq_admin(self.settings, clock=lambda: self.now) as admin:

            for request in (self.routing_request, self.delivery_request):
                with self.subTest(origin=request.origin_kind), self.assertRaises(StorageError):
                    await admin.requeue(request)

        self.assertEqual((self.rows("SELECT * FROM incoming_events"),
                          self.rows("SELECT * FROM deliveries"),
                          self.rows("SELECT * FROM dead_letters")), before)

    async def test_reads_persisted_context_when_snapshot_bytes_are_invalid(self) -> None:
        """Given invalid historical bytes; When reading contexts; Then return raw preflight data."""
        self.sql("""DROP TRIGGER routing_snapshots_immutable;
            UPDATE routing_snapshots SET rules_json = 'private-invalid-json';""")
        async with open_dlq_admin(self.settings) as admin:

            route = await admin.read_requeue_context("routing-letter")
            delivery = await admin.read_requeue_context("delivery-letter")

        assert isinstance(route, RoutingRequeueContext)
        assert isinstance(delivery, DeliveryRequeueContext)
        assert route.snapshot is not None and delivery.snapshot is not None
        self.assertEqual(route.snapshot.rules_json, "private-invalid-json")
        self.assertEqual(delivery.snapshot.rules_json, "private-invalid-json")
        self.assertEqual(delivery.client_id, "persisted-client")
        self.assertEqual(delivery.request.delivery_id, "failed")
        self.assertEqual(delivery.request.destination, {"url_env": "MISSING_DESTINATION"})

    async def test_returns_none_when_context_origin_is_missing_but_letter_remains(self) -> None:
        """Given orphan letters; When reading admin context; Then never invent origin data."""
        self.sql("DELETE FROM deliveries; DELETE FROM incoming_events;")
        async with open_dlq_admin(self.settings) as admin, open_dlq_reader(self.settings) as reader:

            for identity in ("routing-letter", "delivery-letter", "missing"):
                with self.subTest(identity=identity):
                    self.assertIsNone(await admin.read_requeue_context(identity))

            self.assertEqual(len(await reader.list_dead_letters(limit=50)), 2)
            self.assertEqual(await admin.requeue(self.routing_request), "conflict")
            self.assertEqual(await admin.requeue(self.delivery_request), "conflict")
