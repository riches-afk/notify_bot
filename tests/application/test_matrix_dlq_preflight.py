import asyncio
import subprocess
import sys
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.dlq import requeue_dead_letter, show_dead_letter
from relay_engine.application.dlq_preflight import validate_requeue
from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing import open_routing
from relay_engine.domain.dlq import DeliveryRequeueContext, RoutingRequeueContext
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit, CandidateQuery
from relay_engine.infrastructure.config_schema import ClientConfig, TargetConfig
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_dlq import open_dlq_reader
from tests.application.matrix_registry_wiring_fixture import (
    MatrixRegistryWiringFixture,
    matrix_preflight_guard,
)


class MatrixDlqPreflightTests(MatrixRegistryWiringFixture):
    def setUp(self) -> None:
        super().setUp()
        self.contexts = (DeliveryRequeueContext(
            dead_letter_id="dead-delivery", dead_letter_state="open", origin_id="delivery",
            origin_status="dead", config_hash=self.snapshot.config_hash, snapshot=self.snapshot,
            client_id="notices", request=self.candidate.request,
        ), RoutingRequeueContext(
            dead_letter_id="dead-routing", dead_letter_state="open", origin_id="event",
            origin_status="dead", config_hash=self.snapshot.config_hash, snapshot=self.snapshot,
        ))
        self.config = self.config.model_copy(update={
            "clients": (*self.config.clients, ClientConfig(
                id="unrelated-matrix", plugin="matrix_e2ee", options={
                    "homeserver_env": "UNRELATED_HOMESERVER", "user_id_env": "UNRELATED_USER",
                    "device_id_env": "UNRELATED_DEVICE", "access_token_env": "UNRELATED_TOKEN",
                    "pickle_key_env": "UNRELATED_PICKLE",
                },
            ), ClientConfig(id="unrelated-apprise", plugin="apprise")),
            "targets": (*self.config.targets, TargetConfig(
                id="unrelated", client_id="unrelated-apprise", destination={"url_env": "UNSET"},
            )),
            "sources": (self.config.sources[0].model_copy(update={
                "plugin": "unavailable-source", "options": {"authorization": "${ENV:UNSET}"},
            }),),
            "routes": (self.config.routes[0].model_copy(update={"processors": ()}),),
        })

    async def test_validates_selected_values_when_historical_matrix_work_is_requeued(self) -> None:
        """Given missing unrelated secrets; When preflighting history; Then read only Matrix."""
        for context in self.contexts:
            self.secrets.lookups.clear()
            with self.subTest(kind=context.kind), matrix_preflight_guard():

                await validate_requeue(self.config, context, secrets=self.secrets)

            self.assertEqual(set(self.secrets.lookups), set(self.secrets.values))
        self.assertFalse(self.store.exists())
        self.assertFalse(self.database.exists())

    async def test_rejects_selected_values_when_matrix_room_or_identity_is_invalid(self) -> None:
        """Given malformed secrets; When preflighting both origins; Then fail without I/O."""
        cases = (
            ("MATRIX_ROOM_ID", "#alias:example.invalid", "destination_invalid"),
            ("MATRIX_HOMESERVER", "http://matrix.example.invalid", "client_incompatible"),
            ("MATRIX_USER_ID", "relay", "client_incompatible"),
            ("MATRIX_DEVICE_ID", " ", "client_incompatible"),
            ("MATRIX_ACCESS_TOKEN", " ", "client_incompatible"),
            ("MATRIX_PICKLE_KEY", "short", "client_incompatible"),
        )
        for name, value, code in cases:
            with patch.dict(self.secrets.values, {name: value}):
                for context in self.contexts:
                    with (self.subTest(name=name, kind=context.kind), matrix_preflight_guard(),
                          self.assertRaises(SendError) as raised):

                        await validate_requeue(self.config, context, secrets=self.secrets)

                    self.assertEqual(raised.exception.code, code)

    async def test_requires_secret_when_selected_matrix_environment_value_is_missing(self) -> None:
        """Given an absent selected secret; When preflighting; Then reject without crypto state."""
        for name in tuple(self.secrets.values):
            values = {key: value for key, value in self.secrets.values.items() if key != name}
            with (self.subTest(name=name), patch.object(self.secrets, "values", values),
                  matrix_preflight_guard(), self.assertRaises(SendError) as raised):

                await validate_requeue(self.config, self.contexts[0], secrets=self.secrets)

            self.assertEqual(raised.exception.code, "secret_missing")

    async def test_rejects_binding_when_current_configuration_redirects_history(self) -> None:
        """Given changed target/plugin bindings; When preflighting history; Then never redirect."""
        target, client = self.config.targets[0], self.config.clients[0]
        configs = (
            self.config.model_copy(update={"targets": (target.model_copy(update={
                "destination": {"url_env": "UNSET"},
            }),)}),
            self.config.model_copy(update={"targets": (target.model_copy(update={
                "client_id": "unrelated-matrix",
            }),)}),
            self.config.model_copy(update={"clients": (client.model_copy(update={
                "plugin": "apprise", "options": {},
            }),)}),
        )
        for config in configs:
            for context in self.contexts:
                self.secrets.lookups.clear()
                with (self.subTest(kind=context.kind, config=config), matrix_preflight_guard(),
                      self.assertRaises(SendError) as raised):

                    await validate_requeue(config, context, secrets=self.secrets)

                self.assertEqual(raised.exception.code, "client_incompatible")
                self.assertEqual(self.secrets.lookups, [])

    async def seed_dead_letter(self) -> str:
        settings = SqliteSettings(self.database)
        async with open_routing(settings, registry=processor_registry(discover=False)) as session:
            await session.repository.persist_snapshot(self.snapshot)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=(SourceEvent(
                    external_id="synthetic", content=JsonContent(value={"title": "synthetic"}),
                ),)), self.snapshot.config_hash, ExternalIdDedup(),
            )
            await session.repository.commit_batch(commit)
            await session.worker.run_once()
        async with open_delivery_inbox(settings) as repository:
            candidate, = await repository.list_due_candidates(CandidateQuery(2_000_000_000_000, 10))
            await repository.reject_delivery(candidate, SendError("permanent"))
        async with open_dlq_reader(settings) as reader:
            letter, = await reader.list_dead_letters(limit=10)
        self.write_config()
        return letter.id

    async def test_requeues_delivery_when_sdk_and_crypto_state_are_unavailable(self) -> None:
        """Given a durable Matrix DLQ; When requeuing; Then preserve snapshot and target."""
        identifier = await self.seed_dead_letter()

        with matrix_preflight_guard(inbox=False):
            result = await requeue_dead_letter(self.config_path, identifier, secrets=self.secrets)

        self.assertEqual(result, "requeued")
        async with open_delivery_inbox(SqliteSettings(self.database)) as repository:
            candidate, = await repository.list_due_candidates(CandidateQuery(2_000_000_000_000, 10))
            self.assertEqual(candidate.config_hash, self.snapshot.config_hash)
            self.assertEqual(candidate.request.destination, {"url_env": "MATRIX_ROOM_ID"})
            self.assertEqual(await repository.read_snapshot_for_delivery(candidate.config_hash),
                             self.snapshot)
        detail = await show_dead_letter(self.config_path, identifier)
        assert detail is not None
        self.assertEqual((detail.summary.state, detail.total_attempts), ("requeued", 0))
        self.assertEqual(set(self.secrets.lookups), set(self.secrets.values))
        self.assertFalse(self.store.exists())

    async def test_rejects_snapshot_when_historical_hash_is_changed(self) -> None:
        """Given mismatched history; When preflighting; Then reject before resolving any secrets."""
        context = replace(self.contexts[0], config_hash="f" * 64)
        with matrix_preflight_guard(), self.assertRaises(SendError) as raised:

            await validate_requeue(self.config, context, secrets=self.secrets)

        self.assertEqual(raised.exception.code, "snapshot_incompatible")
        self.assertEqual(self.secrets.lookups, [])

    async def test_reads_cold_status_when_matrix_sdk_and_all_secrets_are_unavailable(self) -> None:
        """Given blocked discovery/SDK/secrets; When reading Matrix status/DLQ CLI; Then succeed."""
        await self.seed_dead_letter()
        script = (
            "import sys; sys.modules.update(dict.fromkeys(('nio', 'vodozemac', 'peewee', "
            "'aiohttp', 'relay_engine.application.client_registry'))); "
            "from unittest.mock import patch; from relay_engine.cli import main; "
            "from relay_engine.infrastructure.registry import Registry; "
            "from relay_engine.infrastructure.secrets import SecretResolver; "
            "patch.object(Registry, 'discover', side_effect=AssertionError('discovery')).start(); "
            "patch.object(SecretResolver, 'get', side_effect=AssertionError('secret')).start(); "
            "raise SystemExit(main(sys.argv[1:]))"
        )
        for command in (("status",), ("dlq", "list")):
            with self.subTest(command=command):
                process = await asyncio.to_thread(subprocess.run, [
                    sys.executable, "-c", script, *command, "-c", str(self.config_path),
                ], capture_output=True, text=True, check=False, timeout=10,
                    env={"PYTHONPATH": "src:."})

                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertNotIn("Traceback", process.stderr)
        self.assertFalse(self.store.exists())
