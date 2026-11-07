from pydantic import TypeAdapter

from relay_engine.infrastructure.config_schema import ProcessorConfig
from tests.application.dlq_application_fixture import DlqApplicationFixture


class DlqRequeueCliTests(DlqApplicationFixture):
    async def test_requeues_only_failed_target_when_only_its_secret_is_provided(self) -> None:
        """Given A succeeded/B dead and B URL only; When requeuing; Then validate without HTTP."""
        server = await self.start_server()
        sibling = self.rows("SELECT * FROM deliveries WHERE target_id='A'")
        history = self.rows("SELECT * FROM delivery_attempts")

        code, output, error = await self.invoke(
            ("dlq", "requeue", "-c", str(self.config_path), self.delivery_id),
            environment={"B_URL": server.url},
        )

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output), {"result": "requeued"})
        self.assertEqual(server.records.qsize(), 0)
        self.assertEqual(self.rows("SELECT * FROM deliveries WHERE target_id='A'"), sibling)
        self.assertEqual(self.rows("SELECT * FROM delivery_attempts"), history)
        self.assertEqual(self.rows("SELECT status,attempts FROM deliveries WHERE target_id='B'"),
                         (("pending", 0),))

    async def test_requeues_routing_when_current_rules_and_source_plugin_are_unusable(self) -> None:
        """Given unusable current rules; When routing requeues; Then validate historical rules."""
        server = await self.start_server()
        self.config = self.config.model_copy(update={"routes": (
            self.config.routes[0].model_copy(update={
                "processors": (ProcessorConfig(plugin="unavailable_current_processor"),),
            }),
        )})
        self.write_config()
        deliveries = self.rows("SELECT * FROM deliveries")

        code, output, error = await self.invoke(
            ("dlq", "requeue", "-c", str(self.config_path), self.routing_id),
            environment={"A_URL": server.url, "B_URL": server.url},
        )

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output), {"result": "requeued"})
        self.assertEqual(server.records.qsize(), 0)
        self.assertEqual(self.rows("SELECT * FROM deliveries"), deliveries)
        self.assertEqual(self.rows("SELECT status,route_attempts FROM incoming_events "
                                   "WHERE id IN (SELECT origin_id FROM dead_letters "
                                   "WHERE origin_kind='routing')"), (("pending", 0),))

    async def test_stays_cold_when_already_requeued_id_is_replayed_for_either_origin(self) -> None:
        """Given requeued IDs then removed origins; When replayed with blocked SDK; Then noop."""
        server = await self.start_server()
        for identity in (self.delivery_id, self.routing_id):
            code, _, error = await self.invoke(
                ("dlq", "requeue", "-c", str(self.config_path), identity),
                environment={"A_URL": server.url, "B_URL": server.url},
            )
            self.assertEqual((code, error), (0, ""))
        self.sql("DELETE FROM deliveries; DELETE FROM incoming_events")
        self.config = self.config.model_copy(update={"clients": (), "targets": ()})
        self.write_config()
        before = self.state()
        for identity in (self.delivery_id, self.routing_id):

            code, output, error = await self.invoke(
                ("dlq", "requeue", "-c", str(self.config_path), identity), blocked=True,
            )

            self.assertEqual((code, error), (0, ""))
            self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output),
                             {"result": "already_requeued"})
        self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT requeue_count FROM dead_letters"), ((1,), (1,)))
        self.assertEqual(server.records.qsize(), 0)

    async def test_rejects_preflight_when_relevant_secret_is_missing_or_invalid(self) -> None:
        """Given missing/invalid selected secret; When CLI requeues; Then fail safely, no writes."""
        before = self.state()
        for environment in ({}, {"B_URL": "synthetic-secret"}):

            code, output, error = await self.invoke(
                ("dlq", "requeue", "-c", str(self.config_path), self.delivery_id),
                environment=environment,
            )

            self.assertEqual(code, 1)
            self.assertEqual(output, "")
            self.assertNotIn("synthetic-secret", error)
            self.assertNotIn("Traceback", error)
            self.assertIn("secret_missing" if not environment else "destination_invalid", error)
            self.assertEqual(self.state(), before)

    async def test_fails_before_sdk_when_historical_snapshot_hash_is_invalid(self) -> None:
        """Given corrupt history and blocked SDK; When either origin requeues; Then fail safely."""
        self.sql("DROP TRIGGER routing_snapshots_immutable;"
                 "UPDATE routing_snapshots SET rules_json='synthetic-secret'")
        before = self.state()
        for identity in (self.delivery_id, self.routing_id):

            code, output, error = await self.invoke(
                ("dlq", "requeue", "-c", str(self.config_path), identity), blocked=True,
            )

            self.assertEqual(code, 1)
            self.assertEqual(output, "")
            self.assertIn("snapshot_incompatible", error)
            self.assertNotIn("synthetic-secret", error)
            self.assertNotIn("Traceback", error)
        self.assertEqual(self.state(), before)

    async def test_rejects_redirect_when_current_target_reference_changes(self) -> None:
        """Given changed destination identity; When requeuing; Then never redirect there."""
        server = await self.start_server()
        targets = self.config.targets
        self.config = self.config.model_copy(update={"targets": (
            targets[0], targets[1].model_copy(update={"destination": {"url_env": "OTHER_URL"}}),
        )})
        self.write_config()
        before = self.state()

        code, output, error = await self.invoke(
            ("dlq", "requeue", "-c", str(self.config_path), self.delivery_id),
            environment={"B_URL": server.url, "OTHER_URL": server.url},
        )

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("client_incompatible", error)
        self.assertNotIn(server.url, error)
        self.assertEqual(server.records.qsize(), 0)
        self.assertEqual(self.state(), before)
