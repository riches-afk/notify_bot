from unittest import TestCase

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import ProcessorConfig
from relay_engine.infrastructure.routing_snapshot import RoutingSourceIdentity
from tests.application.routing_fixture import historic_payload, historic_snapshot, snapshot_from


class SnapshotValidationTests(TestCase):
    def test_rejects_envelope_when_hash_json_or_schema_is_invalid(self) -> None:
        """Given untrusted stored envelopes; When compiling; Then classify only snapshot errors."""
        snapshot = historic_snapshot()
        cases = (
            RoutingSnapshot("0" * 64, snapshot.rules_json),
            RoutingSnapshot(snapshot.config_hash, "{"),
            RoutingSnapshot(snapshot.config_hash, '{"routes":[]}'),
        )
        compiler = RoutingCompiler(processor_registry(discover=False))

        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(RoutingError) as failure:
                compiler.compile(invalid)
            self.assertEqual(failure.exception.code, "snapshot_incompatible")

    def test_rejects_graph_when_ids_or_references_are_invalid(self) -> None:
        """Given canonically hashed invalid graphs; When compiling; Then reject all references."""
        payload = historic_payload()
        route = payload.routes[0]
        target = payload.targets[0]
        cases = (
            payload.model_copy(update={"sources": (RoutingSourceIdentity(id=""),)}),
            payload.model_copy(update={"sources": payload.sources * 2}),
            payload.model_copy(update={"clients": payload.clients * 2}),
            payload.model_copy(update={"targets": payload.targets * 2}),
            payload.model_copy(update={"routes": payload.routes * 2}),
            payload.model_copy(update={"targets": (target.model_copy(
                update={"client_id": "missing"}
            ),)}),
            payload.model_copy(update={"routes": (route.model_copy(
                update={"source_ids": ("missing",)}
            ),)}),
            payload.model_copy(update={"routes": (route.model_copy(
                update={"target_ids": ("missing",)}
            ),)}),
            payload.model_copy(update={"routes": (route.model_copy(
                update={"source_ids": ("feed", "feed")}
            ),)}),
            payload.model_copy(update={"routes": (route.model_copy(
                update={"target_ids": ("alerts", "alerts")}
            ),)}),
        )
        compiler = RoutingCompiler(processor_registry(discover=False))

        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(RoutingError) as failure:
                compiler.compile(snapshot_from(invalid))
            self.assertEqual(failure.exception.code, "snapshot_incompatible")

    def test_rejects_options_when_historic_processor_schema_is_incompatible(self) -> None:
        """Given invalid historic options; When compiling; Then report plugin incompatibility."""
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={
            "processors": (ProcessorConfig(
                plugin="json_to_text", options={"template": "{bad.x}"}
            ),),
        })

        with self.assertRaises(RoutingError) as failure:
            RoutingCompiler(processor_registry(discover=False)).compile(
                snapshot_from(payload.model_copy(update={"routes": (route,)}))
            )

        self.assertEqual(failure.exception.code, "plugin_incompatible")

    def test_rejects_client_when_historic_plugin_is_unavailable(self) -> None:
        """Given missing historic client metadata; When compiling; Then report missing plugin."""
        payload = historic_payload()
        client = payload.clients[0].model_copy(update={"plugin": "uninstalled"})

        with self.assertRaises(RoutingError) as failure:
            RoutingCompiler(processor_registry(discover=False)).compile(
                snapshot_from(payload.model_copy(update={"clients": (client,)}))
            )

        self.assertEqual(failure.exception.code, "plugin_missing")
