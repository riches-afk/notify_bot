from unittest.mock import patch

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.application.routing import open_routing
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.domain.models import JsonContent, SourceEvent
from relay_engine.infrastructure.config_schema import (
    JsonFieldCondition,
    ProcessorConfig,
    RouteCondition,
)
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.routing_diagnostics_fixture import (
    LegacyDispatchProbe,
    RoutingDiagnosticsFixture,
)
from tests.application.routing_fixture import historic_payload, snapshot_from
from tests.application.test_routing_session import titled


class RoutingDiagnosticsTests(RoutingDiagnosticsFixture):
    async def test_observes_transform_and_ack_when_historical_route_matches(self) -> None:
        # Given a durable JSON event and the real historical JSON-to-text processor.
        await self.ingest_historic((titled("one"),))

        # When the public worker evaluates and persists the fanout.
        examined = await self.worker.run_once()

        # Then only evaluation owns a duration; fanout separates requests from call ACKs.
        records = self.diagnostics.drain_records()
        self.assertEqual(examined, 1)
        self.assertEqual([record.detail.stage for record in records],
                         ["snapshot", "route", "processor", "fanout", "fanout"])
        self.assertEqual(records[1].detail.measurements.duration_ms, 125)
        self.assertEqual(self.monotonic.calls, 2)
        processor = records[2]
        self.assertEqual(processor.correlation.processor_id, "processor-1")
        self.assertEqual(processor.correlation.route_id, "route")
        self.assertEqual(processor.correlation.source_id, "feed")
        self.assertIsNotNone(processor.correlation.event_id)
        self.assertEqual(processor.detail.measurements.content_kind, "text")
        self.assertTrue(processor.detail.measurements.changed)
        self.assertIsNone(processor.detail.measurements.duration_ms)
        self.assertEqual([(record.detail.reason, record.detail.measurements.item_count)
                          for record in records[-2:]], [("request", 1), ("storage", 1)])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)

    async def test_observes_skips_when_source_or_predicate_does_not_match(self) -> None:
        # Given real historical routes behind an unmatched source or JSON predicate.
        payload = historic_payload()
        source = payload.sources[0].model_copy(update={"id": "other"})
        route = payload.routes[0]
        snapshot = snapshot_from(payload.model_copy(update={
            "sources": (*payload.sources, source),
            "routes": (
                route.model_copy(update={"id": "source-miss", "source_ids": ("other",)}),
                route.model_copy(update={"id": "predicate-miss", "when": RouteCondition(
                    json_field=JsonFieldCondition(path="status", operator="equals", value="ready"),
                )}),
            ),
        }))
        await self.ingest((titled("one"),), snapshot)

        # When the worker routes the original event.
        await self.worker.run_once()

        # Then both decisions are skips, no processors run, and empty completion is ACKed.
        records = self.diagnostics.drain_records()
        skips = [record for record in records if record.detail.outcome == "skipped"]
        self.assertEqual([record.correlation.route_id for record in skips],
                         ["source-miss", "predicate-miss"])
        self.assertTrue(all(record.detail.reason == "filtered" for record in skips))
        self.assertFalse(any(record.detail.stage == "processor" for record in records))
        self.assertEqual(records[-1].detail.measurements.item_count, 0)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")

    async def test_observes_drop_when_real_filter_rejects_transformed_content(self) -> None:
        # Given a real conversion followed by a rejecting keyword filter.
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={"processors": (
            *payload.routes[0].processors,
            ProcessorConfig(plugin="keyword_filter", options={"keywords": ["absent"]}),
        )})
        await self.ingest((titled("one"),), snapshot_from(payload.model_copy(update={
            "routes": (route,),
        })))

        # When the worker evaluates the chain once.
        await self.worker.run_once()

        # Then keep/drop have distinct outcomes and no requested fanout is fabricated.
        records = self.diagnostics.drain_records()
        processors = [record for record in records if record.detail.stage == "processor"]
        self.assertEqual([record.detail.outcome for record in processors], ["succeeded", "skipped"])
        self.assertEqual([record.correlation.processor_id for record in processors],
                         ["processor-1", "processor-2"])
        self.assertEqual(processors[1].detail.reason, "filtered")
        self.assertFalse(any(record.detail.reason == "request" for record in records))
        self.assertEqual(records[-1].detail.measurements.item_count, 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)

    async def test_uses_event_snapshot_when_newer_configuration_is_also_durable(self) -> None:
        # Given old pending work and a newer snapshot with different route and template values.
        payload = historic_payload()
        historic = payload.routes[0].model_copy(update={"id": "historical"})
        original = snapshot_from(payload.model_copy(update={"routes": (historic,)}))
        await self.ingest((titled("old", "historical-content"),), original)
        current = payload.routes[0].model_copy(update={
            "id": "current", "processors": (ProcessorConfig(
                plugin="json_to_text", options={"template": "current-content"},
            ),),
        })
        await self.repository.persist_snapshot(snapshot_from(payload.model_copy(update={
            "routes": (current,),
        })))

        # When the worker routes the previously admitted event.
        await self.worker.run_once()

        # Then diagnostics and durable content describe the event's historical route.
        records = self.diagnostics.drain_records()
        route_ids = {record.correlation.route_id for record in records}
        self.assertEqual(route_ids, {None, "historical"})
        self.assertEqual(self.scalar(
            "SELECT json_extract(content_json, '$.text') FROM deliveries"
        ), "historical-content")

    async def test_reports_omissions_when_trace_cap_is_reached_before_fanout_finishes(self) -> None:
        # Given 300 matching real processor routes, generating 600 trace decisions.
        payload = historic_payload()
        routes = tuple(payload.routes[0].model_copy(update={"id": f"route-{index}"})
                       for index in range(300))
        await self.ingest((titled("one"),), snapshot_from(payload.model_copy(update={
            "routes": routes,
        })))

        # When the worker requests the bounded pure trace and completes every route.
        await self.worker.run_once()

        # Then the omitted count describes unknown trace detail, not skipped execution.
        records = self.diagnostics.drain_records()
        omitted, = [record for record in records if record.detail.reason == "limit"]
        self.assertEqual((omitted.detail.stage, omitted.detail.outcome), ("route", "unknown"))
        self.assertEqual(omitted.detail.measurements.item_count, 344)
        self.assertEqual(len(records), 260)
        self.assertEqual(records[-1].detail.measurements.item_count, 300)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 300)

    async def test_forwards_observer_when_open_routing_is_explicitly_opted_in(self) -> None:
        # Given a pending event and an explicitly supplied observer on the public opener.
        await self.ingest_historic((titled("one"),))
        async with open_routing(
            SqliteSettings(self.path), registry=self.registry, clock=lambda: self.now,
            diagnostics=self.diagnostics,
        ) as session:
            # When the caller explicitly drives the session worker.
            await session.worker.run_once()

        # Then composition forwarded the observer without starting implicit tasks.
        records = self.diagnostics.drain_records()
        self.assertEqual(records[0].detail.stage, "snapshot")
        self.assertEqual(records[-1].detail.reason, "storage")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)

    async def test_uses_legacy_route_without_metadata_when_debug_is_disabled(self) -> None:
        # Given a disabled observer and a probe for the worker's legacy dispatch surface.
        await self.ingest_historic((SourceEvent(
            external_id="one", content=JsonContent(value={"title": "old"}),
        ),))
        worker = RoutingWorker(
            self.repository, RoutingCompiler(self.registry), clock=lambda: self.now,
            diagnostics=NullDiagnostics(), monotonic=self.monotonic,
        )
        probe = LegacyDispatchProbe()
        worker._router = probe

        # When DEBUG is off, constructing diagnostic metadata must remain unreachable.
        with patch("relay_engine.application.routing_worker.RoutingDiagnostics",
                   side_effect=AssertionError("metadata constructed while disabled")):
            await worker.run_once()

        # Then the worker used route, never its explicit evaluate path or diagnostic clock.
        self.assertEqual(probe.calls, 1)
        self.assertEqual(self.monotonic.calls, 0)
        self.assertEqual(self.diagnostics.drain_records(), ())
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
