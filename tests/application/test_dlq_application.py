import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

from relay_engine.application.dlq import requeue_dead_letter, show_dead_letter
from relay_engine.application.dlq_preflight import validate_requeue
from relay_engine.contracts.dlq import DlqAdministrator
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.dlq import RequeueContext
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.repository import ClaimQuery
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin
from tests.application.delivery_binding_fixture import RecordingProcessorFactory
from tests.application.dlq_application_fixture import DlqApplicationFixture


class DlqApplicationTests(DlqApplicationFixture):
    async def test_shows_history_when_real_delivery_retries_exhaust(self) -> None:
        """Given real routed fan-out and six failures; When inspecting; Then expose safe history."""
        detail = await show_dead_letter(self.config_path, self.delivery_id)

        assert detail is not None
        self.assertEqual(detail.origin_status, "dead")
        self.assertEqual([attempt.attempt_no for attempt in detail.attempts], [6, 5, 4, 3, 2, 1])

    async def test_retains_history_when_delivery_requeue_starts_a_new_cycle(self) -> None:
        """Given A succeeded/B died; When requeued; Then retain A/history and claim 7/cycle 1."""
        sibling = self.rows("SELECT * FROM deliveries WHERE target_id = 'A'")
        history = self.rows("SELECT * FROM delivery_attempts")

        result = await requeue_dead_letter(
            self.config_path, self.delivery_id, secrets=self.secrets, registry=self.registry,
        )

        self.assertEqual(result, "requeued")
        self.assertEqual(self.rows("SELECT * FROM deliveries WHERE target_id = 'A'"), sibling)
        self.assertEqual(self.rows("SELECT * FROM delivery_attempts"), history)
        self.assertEqual(self.client.validated, ["B_URL"])
        self.assertTrue(self.client.closed)
        claim, = await self.delivery.claim_due(ClaimQuery(2_000_000_000_000, 120_000, 10))
        self.assertEqual((claim.request.delivery_id, claim.attempt_no, claim.cycle_attempt_no),
                         (self.failed_id, 7, 1))

    async def test_skips_old_processors_when_final_delivery_is_requeued(self) -> None:
        """Given no old processor plugin; When requeuing final content; Then validate only B."""
        self.registry = self.make_registry(processors=False)

        result = await self.requeue(self.delivery_id)

        self.assertEqual(result, "requeued")
        self.assertEqual(self.client.validated, ["B_URL"])

    async def test_compiles_old_rules_when_routing_is_requeued_without_processing(self) -> None:
        """Given changed current rules; When requeuing routing; Then compile old rules, not data."""
        self.secrets = SecretResolver({"A_URL": "synthetic", "B_URL": "synthetic"})
        self.client.secrets = self.secrets
        self.registry = self.make_registry(processors=False)
        factory = RecordingProcessorFactory()
        self.registry.register("processors", "json_to_text", factory)
        deliveries = self.rows("SELECT * FROM deliveries")

        result = await self.requeue(self.routing_id)

        self.assertEqual(result, "requeued")
        self.assertEqual(factory.templates, ["{title}"])
        self.assertCountEqual(self.client.validated, ["A_URL", "B_URL"])
        self.assertEqual(self.rows("SELECT * FROM deliveries"), deliveries)
        detail = await show_dead_letter(self.config_path, self.routing_id)
        assert detail is not None
        self.assertEqual((detail.origin_status, detail.route_attempts), ("pending", 0))

    async def test_preserves_state_when_required_secret_or_old_processor_is_missing(self) -> None:
        """Given unavailable prerequisites; When preflighting either origin; Then mutate nothing."""
        self.registry = self.make_registry(processors=False)
        for identity, code in ((self.routing_id, "snapshot_incompatible"),
                               (self.delivery_id, "secret_missing")):
            self.client.secrets = SecretResolver({})
            before = self.state()

            with self.subTest(identity=identity), self.assertRaises(SendError) as raised:
                await self.requeue(identity)

            self.assertEqual(raised.exception.code, code)
            self.assertEqual(self.state(), before)

    async def test_preserves_state_when_current_target_or_client_is_incompatible(self) -> None:
        """Given remapped targets/plugins/options; When preflighting; Then never redirect."""
        original = self.config
        target = original.targets[1]
        client = original.clients[0]
        updates = (
            {"targets": (original.targets[0], target.model_copy(update={
                "destination": {"url_env": "OTHER_URL"},
            }))},
            {"targets": (original.targets[0], target.model_copy(update={
                "client_id": "unrelated",
            }))},
            {"clients": (client.model_copy(update={"plugin": "missing"}),)},
            {"clients": (client.model_copy(update={"enabled": False}),)},
            {"clients": (client.model_copy(update={"options": {"unknown": "private"}}),)},
        )
        for update in updates:
            self.config = original.model_copy(update=update)
            self.write_config()
            before = self.state()

            with self.subTest(update=update), self.assertRaises(SendError):
                await self.requeue(self.delivery_id)

            self.assertEqual(self.state(), before)
            self.assertEqual(self.client.validated, [])

    async def test_rejects_history_when_hash_or_snapshot_is_invalid(self) -> None:
        """Given corrupt/missing history; When requeuing; Then reject before Clients."""
        self.sql("DROP TRIGGER routing_snapshots_immutable")
        for statement in ("UPDATE routing_snapshots SET rules_json = '{}'",
                          "DELETE FROM routing_snapshots"):
            self.sql(statement)
            before = self.state()

            with patch("relay_engine.application.dlq_preflight.open_client_runtime",
                       side_effect=AssertionError("runtime must stay cold")):
                for identity in (self.routing_id, self.delivery_id):
                    with self.subTest(identity=identity), self.assertRaises(SendError) as raised:
                        await self.requeue(identity)
                    self.assertEqual(raised.exception.code, "snapshot_incompatible")

            self.assertEqual(self.state(), before)

    async def test_stays_noop_when_old_delivery_id_dies_again_and_config_is_unusable(self) -> None:
        """Given a requeued ID and later death; When replayed; Then retain the new open death."""
        await self.requeue(self.delivery_id)
        self.now = 2_000_000_000_000
        claim, = await self.delivery.claim_due(ClaimQuery(self.now, 120_000, 10))
        await self.delivery.finish_failure(claim, SendError("permanent"))
        self.config = self.config.model_copy(update={"clients": (), "targets": ()})
        self.write_config()
        before = self.state()

        with patch("relay_engine.application.dlq_preflight.open_client_runtime",
                   side_effect=AssertionError("old IDs must not preflight")):
            result = await self.requeue(self.delivery_id)

        self.assertEqual(result, "already_requeued")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT requeue_count FROM dead_letters WHERE state='requeued'"),
                         ((1,),))

    async def test_returns_conflict_when_open_origin_is_orphaned(self) -> None:
        """Given orphan letters; When inspected/requeued; Then expose absence without mutation."""
        self.sql("DELETE FROM deliveries; DELETE FROM incoming_events;")
        before = self.state()
        for identity in (self.routing_id, self.delivery_id):
            detail = await show_dead_letter(self.config_path, identity)

            result = await self.requeue(identity)

            assert detail is not None
            self.assertIsNone(detail.origin_status)
            self.assertEqual(result, "conflict")
            self.assertEqual(self.state(), before)

    async def test_closes_runtime_when_hook_raises_configuration_error(self) -> None:
        """Given a hook config error; When preflighting; Then return safe failure and close."""
        before = self.state()
        with (
            patch.object(type(self.client), "validate_destination", side_effect=ConfigurationError(
                "synthetic-secret", "synthetic-secret",
            )), self.assertRaises(SendError) as raised,
        ):
            await self.requeue(self.delivery_id)

        self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertTrue(self.client.closed)
        self.assertEqual(self.state(), before)

    async def test_commits_once_when_validated_admins_race_after_preflight_closes(self) -> None:
        """Given two completed preflights; When admin CAS races; Then change the audit once."""
        ready = asyncio.Event()
        preflight_lock = asyncio.Lock()
        finished = 0

        async def validate(
            config: RelayConfig, context: RequeueContext, *,
            secrets: SecretProvider | None = None, registry: Registry | None = None,
        ) -> None:
            nonlocal finished
            async with preflight_lock:
                await validate_requeue(config, context, secrets=secrets, registry=registry)
                finished += 1
                if finished == 2:
                    ready.set()
            await ready.wait()

        with patch("relay_engine.application.dlq_preflight.validate_requeue", new=validate):
            async with asyncio.timeout(5):

                results = await asyncio.gather(self.requeue(self.delivery_id),
                                               self.requeue(self.delivery_id))

        self.assertCountEqual(results, ["requeued", "already_requeued"])
        self.assertEqual(self.rows("SELECT requeue_count FROM dead_letters WHERE state='requeued'"),
                         ((1,),))

    async def test_preserves_state_when_origin_changes_during_preflight(self) -> None:
        """Given origin changed during validation; When CAS runs; Then return conflict."""
        async def changed(
            config: RelayConfig, context: RequeueContext, *,
            secrets: SecretProvider | None = None, registry: Registry | None = None,
        ) -> None:
            await validate_requeue(config, context, secrets=secrets, registry=registry)
            self.sql("UPDATE deliveries SET status='succeeded' WHERE target_id='B'")

        with patch("relay_engine.application.dlq_preflight.validate_requeue", new=changed):

            result = await self.requeue(self.delivery_id)

        self.assertEqual(result, "conflict")
        detail = await show_dead_letter(self.config_path, self.delivery_id)
        assert detail is not None
        self.assertEqual((detail.summary.state, detail.summary.requeue_count), ("open", 0))

    async def test_releases_inspection_session_when_preflight_begins(self) -> None:
        """Given preflight; When requeuing; Then close SQL before SDK and SDK before mutation."""
        active = False
        openings = 0

        @asynccontextmanager
        async def tracked(settings: SqliteSettings) -> AsyncIterator[DlqAdministrator]:
            nonlocal active, openings
            openings += 1
            if openings == 2:
                self.assertTrue(self.client.closed)
            async with open_dlq_admin(settings) as admin:
                active = True
                try:
                    yield admin
                finally:
                    active = False

        async def unlocked(
            config: RelayConfig, context: RequeueContext, *,
            secrets: SecretProvider | None = None, registry: Registry | None = None,
        ) -> None:
            self.assertFalse(active)
            await validate_requeue(config, context, secrets=secrets, registry=registry)

        with (patch("relay_engine.application.dlq_preflight.validate_requeue", new=unlocked),
              patch("relay_engine.application.dlq.open_dlq_admin", new=tracked)):

            result = await self.requeue(self.delivery_id)

        self.assertEqual(result, "requeued")
