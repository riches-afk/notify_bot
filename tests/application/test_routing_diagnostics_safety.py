import json
from dataclasses import asdict
from sys import exception
from unittest.mock import patch

from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_errors import RoutingErrorCode, RoutingFailure
from relay_engine.infrastructure.config_schema import (
    JsonFieldCondition,
    ProcessorConfig,
    RouteCondition,
)
from tests.application.processor_fixture import FixedFactory, blocking_snapshot
from tests.application.routing_diagnostics_fixture import RoutingDiagnosticsFixture
from tests.application.routing_fixture import historic_payload, snapshot_from
from tests.application.test_routing_session import titled
from tests.unit.processing_evaluation_fixture import FalsyRoutingError, RaiseProcessing


class RoutingDiagnosticsSafetyTests(RoutingDiagnosticsFixture):
    async def test_excludes_canaries_when_payload_and_snapshot_contain_private_values(self) -> None:
        # Given exact canaries in content, external/dedup ID, attributes and configuration values.
        canaries = (
            "CANARY_BODY_01", "CANARY_EXTERNAL_02", "CANARY_ATTRIBUTE_03",
            "CANARY_TEMPLATE_04", "CANARY_DESTINATION_05", "CANARY_PREDICATE_06",
        )
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={"processors": (ProcessorConfig(
            plugin="json_to_text", options={"template": "{title} " + canaries[3]},
        ),)})
        skipped = route.model_copy(update={"id": "skip", "when": RouteCondition(
            json_field=JsonFieldCondition(path="title", operator="equals", value=canaries[5]),
        )})
        target = payload.targets[0].model_copy(update={
            "destination": {"url_env": canaries[4]},
        })
        snapshot = snapshot_from(payload.model_copy(update={
            "routes": (route, skipped), "targets": (target,),
        }))
        await self.ingest((SourceEvent(
            external_id=canaries[1], content=JsonContent(value={"title": canaries[0]}),
            attributes={"private": canaries[2]},
        ),), snapshot)

        # When real routing emits the safe, closed diagnostic records.
        await self.worker.run_once()

        # Then no exact canary survives and useful diagnostics were not simply discarded.
        records = self.diagnostics.drain_records()
        encoded = json.dumps([asdict(record) for record in records])
        for canary in canaries:
            self.assertNotIn(canary, encoded)
        self.assertEqual(self.diagnostics.dropped, 0)
        self.assertTrue(any(record.detail.stage == "processor" for record in records))
        self.assertTrue(all(record.detail.measurements.byte_count is None for record in records))

    async def test_omits_long_ids_when_valid_configured_and_engine_ids_exceed_bounds(self) -> None:
        # Given valid 65-character configured IDs and an oversized stored engine event ID.
        identity = "x" * 65
        payload = historic_payload()
        snapshot = snapshot_from(payload.model_copy(update={
            "sources": (payload.sources[0].model_copy(update={"id": identity}),),
            "clients": (payload.clients[0].model_copy(update={"id": identity}),),
            "targets": (payload.targets[0].model_copy(update={
                "id": identity, "client_id": identity,
            }),),
            "routes": (payload.routes[0].model_copy(update={
                "id": identity, "source_ids": (identity,), "target_ids": (identity,),
            }),),
        }))
        await self.repository.persist_snapshot(snapshot)
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            identity, SourceBatch(events=(titled("one"),)), snapshot.config_hash, ExternalIdDedup(),
        )
        await self.repository.commit_batch(commit)
        self.sql("UPDATE incoming_events SET id='" + identity + "', "
                 "payload_json=json_set(payload_json, '$.id', '" + identity + "');")

        # When the worker evaluates and persists the otherwise valid historical route.
        await self.worker.run_once()

        # Then oversized IDs are omitted without truncation, dropped records, or routing changes.
        records = self.diagnostics.drain_records()
        self.assertGreater(len(records), 0)
        self.assertTrue(all(record.correlation.event_id is None for record in records))
        self.assertTrue(all(record.correlation.source_id is None for record in records))
        self.assertTrue(all(record.correlation.route_id is None for record in records))
        self.assertEqual(self.diagnostics.dropped, 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)

    async def test_preserves_expected_error_identity_when_debug_evaluation_fails(self) -> None:
        # Given a falsy expected error which must never be rendered or replaced.
        error = FalsyRoutingError("processor_failed")
        self.registry.register("processors", "block", FixedFactory(RaiseProcessing(error)))
        await self.ingest((titled("one"),), blocking_snapshot())
        original_failure = RoutingFailure

        def checked_failure(code: RoutingErrorCode) -> RoutingFailure:
            self.assertIs(exception(), error)
            return original_failure(code)

        # When the worker handles the exact expected error returned by the pure evaluation.
        with patch("relay_engine.application.routing_worker.RoutingFailure", checked_failure):
            await self.worker.run_once()

        # Then processor failure is observed and only normal failure-port acknowledgement is logged.
        records = self.diagnostics.drain_records()
        processor, = [record for record in records if record.detail.stage == "processor"]
        self.assertEqual((processor.detail.outcome, processor.detail.reason),
                         ("failed", "processor"))
        self.assertIsNone(processor.detail.measurements.duration_ms)
        self.assertEqual((records[-1].detail.stage, records[-1].detail.reason),
                         ("route", "storage"))
        self.assertEqual(records[-1].detail.outcome, "succeeded")
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 1)

    async def test_observes_snapshot_failure_when_historical_snapshot_is_missing(self) -> None:
        # Given an orphaned durable event with no available historical snapshot.
        await self.ingest_historic((titled("one"),))
        self.sql("PRAGMA foreign_keys=OFF; DELETE FROM routing_snapshots;")

        # When the worker handles the expected snapshot failure.
        await self.worker.run_once()

        # Then only snapshot failure and a normal failure-port ACK are observed, without evaluation.
        records = self.diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome, record.detail.reason)
                          for record in records], [
                              ("snapshot", "failed", "snapshot"), ("route", "succeeded", "storage"),
                          ])
        self.assertEqual(self.monotonic.calls, 0)

    async def test_propagates_fault_when_processor_raises_an_unexpected_error(self) -> None:
        # Given a real plugin fault containing a raw exception-message canary.
        error = RuntimeError("CANARY_UNEXPECTED_ERROR_07")
        self.registry.register("processors", "block", FixedFactory(RaiseProcessing(error)))
        await self.ingest((titled("one"),), blocking_snapshot())

        # When the unexpected fault escapes the single evaluation.
        with self.assertRaises(RuntimeError) as raised:
            await self.worker.run_once()

        # Then identity is preserved and neither a storage ACK nor exception text is emitted.
        self.assertIs(raised.exception, error)
        records = self.diagnostics.drain_records()
        self.assertFalse(any(record.detail.reason == "storage" for record in records))
        self.assertNotIn("CANARY_UNEXPECTED_ERROR_07", json.dumps([asdict(r) for r in records]))
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)

    async def test_propagates_storage_error_when_completion_does_not_acknowledge(self) -> None:
        # Given a successful evaluation and an unavailable completion boundary.
        await self.ingest_historic((titled("one"),))
        error = StorageError("busy")

        # When completion fails before returning normally.
        with (patch.object(self.repository, "complete_routing", side_effect=error),
              self.assertRaises(StorageError) as raised):
            await self.worker.run_once()

        # Then no completion ACK is fabricated and the original error remains visible.
        self.assertIs(raised.exception, error)
        self.assertFalse(any(record.detail.reason == "storage"
                             for record in self.diagnostics.drain_records()))
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")
