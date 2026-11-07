from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonContent, SourceEvent, TextContent
from relay_engine.infrastructure.config_schema import ProcessorConfig
from tests.application.routing_fixture import historic_payload, historic_snapshot, snapshot_from
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture


def titled(identifier: str, title: str = "old") -> SourceEvent:
    return SourceEvent(external_id=identifier, content=JsonContent(value={"title": title}))


class RoutingSessionTests(RoutingSqliteFixture):
    async def test_persists_two_deliveries_when_one_historic_event_matches(self) -> None:
        # Given a historic JSON route with two ordered destinations.
        payload = historic_payload()
        second = payload.targets[0].model_copy(update={
            "id": "second", "destination": {"url_env": "OTHER_DESTINATION"},
        })
        route = payload.routes[0].model_copy(update={"target_ids": ("alerts", "second")})
        snapshot = snapshot_from(payload.model_copy(update={
            "targets": (*payload.targets, second), "routes": (route,),
        }))
        await self.ingest((titled("one"),), snapshot)

        # When the public worker scans the real SQLite inbox.
        examined = await self.worker.run_once()

        # Then both historic destinations and transformed content are durable.
        self.assertEqual(examined, 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 2)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar(
            "SELECT json_extract(content_json, '$.text') FROM deliveries LIMIT 1"
        ), "old")
        self.assertEqual(self.scalar(
            "SELECT json_extract(destination_json, '$.url_env') FROM deliveries "
            "WHERE target_id = 'second'"
        ), "OTHER_DESTINATION")
        self.assertEqual(await self.worker.run_once(), 0)

    async def test_completes_without_delivery_when_no_route_matches(self) -> None:
        # Given a text event and a JSON-only historic route.
        await self.ingest_historic((SourceEvent(
            external_id="text", content=TextContent(text="no match"),
        ),))

        # When scanning the event.
        await self.worker.run_once()

        # Then no-match is terminal, not a pending retry.
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)
        self.assertEqual(await self.worker.run_once(), 0)

    async def test_completes_without_delivery_when_processor_filters_content(self) -> None:
        # Given a valid conversion followed by a nonmatching keyword filter.
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={
            "processors": (*payload.routes[0].processors, ProcessorConfig(
                plugin="keyword_filter", options={"keywords": ["keep"]},
            )),
        })
        await self.ingest((titled("filtered", "discard"),), snapshot_from(
            payload.model_copy(update={"routes": (route,)})
        ))

        # When routing the filtered event.
        await self.worker.run_once()

        # Then filtering completes with no fan-out.
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)

    async def test_retries_entire_event_when_later_route_fails(self) -> None:
        # Given a successful first route and a later missing-field failure.
        payload = historic_payload()
        later = payload.routes[0].model_copy(update={
            "id": "later", "processors": (ProcessorConfig(
                plugin="json_to_text", options={"template": "{missing}"},
            ),),
        })
        await self.ingest((titled("one"),), snapshot_from(payload.model_copy(update={
            "routes": (*payload.routes, later),
        })))

        # When the worker evaluates both routes before committing.
        await self.worker.run_once()

        # Then no earlier route leaks a partial delivery.
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 1)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")

    async def test_continues_with_healthy_event_when_poison_event_precedes_it(self) -> None:
        # Given an earlier poison event and a healthy event with deterministic receipt order.
        await self.ingest_historic((SourceEvent(
            external_id="poison", content=JsonContent(value={}),
        ),))
        self.now += 1
        await self.ingest_historic((titled("healthy"),))

        # When scanning both events sequentially.
        examined = await self.worker.run_once()

        # Then a bounded failure does not block healthy work.
        self.assertEqual(examined, 2)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
        self.assertEqual(self.scalar(
            "SELECT status FROM incoming_events WHERE external_id = 'healthy'"
        ), "routed")
        self.assertEqual(self.scalar(
            "SELECT last_error_code FROM incoming_events WHERE external_id = 'poison'"
        ), "template_missing_field")

    async def test_exhausts_poison_event_when_fixed_clock_reaches_each_retry(self) -> None:
        # Given one poison event and the default three-attempt retry policy.
        await self.ingest_historic((SourceEvent(
            external_id="poison", content=JsonContent(value={}),
        ),))
        await self.worker.run_once()
        self.now += 2000
        await self.worker.run_once()
        self.now += 4000

        # When the third computation fails at its due time.
        examined = await self.worker.run_once()

        # Then one routing dead letter replaces pending work, without deliveries.
        self.assertEqual(examined, 1)
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 3)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "dead")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM dead_letters"), 1)
        self.assertEqual(self.scalar("SELECT origin_kind FROM dead_letters"), "routing")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)
        self.assertEqual(await self.worker.run_once(), 0)

    async def test_bounds_default_scan_when_more_than_fifty_events_are_due(self) -> None:
        # Given more persisted events than the default scan batch.
        await self.ingest_historic(tuple(titled(str(index)) for index in range(51)))

        # When scanning without an explicit limit.
        examined = await self.worker.run_once()

        # Then fifty events are examined and one remains durable for the next scan.
        self.assertEqual(examined, 50)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 50)
        self.assertEqual(await self.worker.run_once(), 1)

    async def test_rejects_limit_when_outside_repository_bounds(self) -> None:
        # Given a worker using the real repository boundary.
        for limit in (0, 1001):
            # When an invalid due-scan limit is requested.
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                await self.worker.run_once(limit)

    async def test_records_snapshot_missing_when_stored_snapshot_cannot_be_found(self) -> None:
        # Given a deliberately damaged database with its foreign-key constraint bypassed.
        await self.ingest_historic((titled("orphan"),))
        self.sql("PRAGMA foreign_keys=OFF; DELETE FROM routing_snapshots;")

        # When routing the orphaned event.
        await self.worker.run_once()

        # Then only the event gets a classified routing failure.
        self.assertEqual(self.scalar(
            "SELECT last_error_code FROM incoming_events"
        ), "snapshot_missing")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 1)

    async def test_records_snapshot_incompatible_when_snapshot_bytes_are_corrupt(self) -> None:
        # Given invalid stored bytes, bypassing the immutable trigger only for fault injection.
        await self.ingest((titled("corrupt"),), historic_snapshot())
        self.sql(
            "DROP TRIGGER routing_snapshots_immutable; "
            "UPDATE routing_snapshots SET rules_json='{';"
        )

        # When the raw routing read passes the envelope to the compiler.
        await self.worker.run_once()

        # Then corruption is bounded poison work rather than a storage read crash.
        self.assertEqual(self.scalar(
            "SELECT last_error_code FROM incoming_events"
        ), "snapshot_incompatible")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 1)
