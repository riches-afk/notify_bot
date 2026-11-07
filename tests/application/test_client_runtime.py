import asyncio
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import patch

from relay_engine.application.client_runtime import ClientRuntime, open_client_runtime
from relay_engine.domain.delivery import DispatchSettings, TargetDispatchLimit
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.infrastructure.config_schema import ClientConfig, EngineConfig, WorkerConfig
from tests.application.blocking_fixture import BlockingOperation
from tests.application.client_runtime_fixture import (
    ClientRuntimeFixture,
    candidate_and_snapshot,
)


class ClientRuntimeTests(ClientRuntimeFixture):
    async def test_closes_partial_clients_when_later_factory_fails(self) -> None:
        """Given one accepted client; When the next factory fails; Then unwind owned resources."""
        self.factory.failure_at = 1

        with self.assertRaises(LookupError) as raised:
            async with open_client_runtime(
                self.config, secrets=self.secrets, registry=self.registry,
            ):
                self.fail("factory failure must precede caller work")

        self.assertIs(raised.exception, self.factory.failure)
        self.assert_released(("0",))

    async def test_owns_clients_when_opening_all_enabled(self) -> None:
        """Given unavailable Source credentials; When opening; Then own only enabled Clients."""
        disabled = ClientConfig(id="disabled", plugin="missing", enabled=False)
        config = self.config.model_copy(update={"clients": (*self.config.clients, disabled)})
        async with open_client_runtime(
            config, secrets=self.secrets, registry=self.registry,
        ) as runtime:
            self.assertEqual(tuple(runtime.clients), ("first", "second"))
            self.assertIs(runtime.registry, self.registry)
            self.assertEqual(runtime.settings, DispatchSettings())
            self.assertEqual(self.secrets.lookups, [])
            self.assertEqual([client.validations for client in self.factory.clients], [[], []])
        self.assert_released(("1", "0"))

    async def test_ignores_unrelated_plugins_when_clients_are_selected(self) -> None:
        """Given an invalid unrelated Client; When selecting one; Then skip unrelated setup."""
        for plugin in ("missing", "recording"):
            with self.subTest(plugin=plugin):
                unrelated = ClientConfig(
                    id="other", plugin=plugin, options={"timeout_seconds": 0},
                )
                config = self.config.model_copy(update={
                    "clients": (self.config.clients[0], unrelated),
                })
                async with open_client_runtime(
                    config, secrets=self.secrets, registry=self.registry, client_ids=("first",),
                ) as runtime:
                    self.assertEqual(tuple(runtime.clients), ("first",))
        self.assertEqual(self.secrets.lookups, [])
        self.assertEqual(len(self.factory.clients), 2)

    async def test_builds_none_when_explicit_selection_is_empty(self) -> None:
        """Given an admin operation without targets; When selecting none; Then create no Clients."""
        async with open_client_runtime(
            self.config, secrets=self.secrets, registry=self.registry, client_ids=(),
        ) as runtime:
            self.assertEqual(dict(runtime.clients), {})
        self.assert_released(())

    async def test_rejects_selection_when_ids_are_invalid(self) -> None:
        """Given invalid selection IDs; When opening; Then reject before factories."""
        disabled = self.config.clients[1].model_copy(update={"enabled": False})
        config = self.config.model_copy(update={"clients": (self.config.clients[0], disabled)})
        for identifiers in (("first", "first"), ("",), ("missing",), ("second",)):
            with self.subTest(ids=identifiers), self.assertRaises(SendError) as raised:
                async with open_client_runtime(
                    config, secrets=self.secrets, registry=self.registry, client_ids=identifiers,
                ):
                    self.fail("invalid selection reached caller")
            self.assertEqual(raised.exception.code, "client_unavailable")
        self.assertEqual(self.factory.clients, [])

    async def test_rejects_duplicates_when_unselected_current_ids_collide(self) -> None:
        """Given duplicate current IDs; When selecting none; Then reject ambiguity."""
        for field in ("clients", "targets"):
            config = self.config.model_copy(update={field: (self.config.clients * 2
                if field == "clients" else self.config.targets * 2)})
            with self.subTest(field=field), self.assertRaises(SendError) as raised:
                async with open_client_runtime(
                    config, secrets=self.secrets, registry=self.registry, client_ids=(),
                ):
                    self.fail("duplicate IDs reached caller")
            self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertEqual(self.factory.clients, [])

    async def test_derives_settings_when_config_has_operational_overrides(self) -> None:
        """Given configured limits; When opening; Then use detached domain values."""
        workers = WorkerConfig.model_validate({
            "dispatch_concurrency": 7, "delivery_lease_seconds": 90,
            "dispatch_scan_interval_seconds": 3,
            "delivery_client_rate_limits": {"first": 2.5},
            "delivery_target_limits": {"alerts": {"max_concurrency": 4, "rate_per_second": 0.5}},
        })
        config = self.config.model_copy(update={
            "workers": workers, "engine": EngineConfig(shutdown_grace_seconds=9),
        })
        async with open_client_runtime(
            config, secrets=self.secrets, registry=self.registry,
        ) as runtime:
            workers.delivery_client_rate_limits.clear()
            workers.delivery_target_limits.clear()
            self.assertEqual(runtime.settings, DispatchSettings(
                global_concurrency=7, lease_seconds=90, scan_interval_seconds=3,
                shutdown_grace_seconds=9, client_rate_limits={"first": 2.5},
                target_limits={"alerts": TargetDispatchLimit(4, 0.5)},
            ))
            self.assertEqual(self.runners[0].concurrency, 7)

    async def test_uses_explicit_settings_when_base_config_differs(self) -> None:
        """Given explicit settings; When opening; Then use them without fallback."""
        settings = DispatchSettings(global_concurrency=1, lease_seconds=21,
                                    scan_interval_seconds=2, shutdown_grace_seconds=8)
        async with open_client_runtime(
            self.config, secrets=self.secrets, registry=self.registry, settings=settings,
        ) as runtime:
            self.assertIs(runtime.settings, settings)
            self.assertEqual(self.runners[0].concurrency, 1)

    async def test_rejects_limits_when_base_ids_are_unknown(self) -> None:
        """Given an unknown limit ID; When overriding settings; Then reject base limits."""
        workers = WorkerConfig(delivery_client_rate_limits={"missing": 1})
        config = self.config.model_copy(update={"workers": workers})
        with self.assertRaises(ConfigurationError):
            async with open_client_runtime(
                config, secrets=self.secrets, registry=self.registry, settings=DispatchSettings(),
            ):
                self.fail("unknown rate ID reached caller")
        self.assertEqual(self.factory.clients, [])

    async def test_copies_clients_when_runtime_is_constructed(self) -> None:
        """Given a mutable input map; When constructing; Then retain a frozen owned mapping."""
        async with open_client_runtime(
            self.config, secrets=self.secrets, registry=self.registry,
        ) as runtime:
            supplied = dict(runtime.clients)
            owned = ClientRuntime(supplied, runtime.registry, runtime.bindings, runtime.settings)
            supplied.clear()
            self.assertEqual(tuple(owned.clients), ("first", "second"))
            self.assertIsInstance(owned.clients, MappingProxyType)
            with self.assertRaises(FrozenInstanceError):
                attribute = "settings"
                setattr(owned, attribute, DispatchSettings())

    async def test_closes_clients_when_binding_construction_fails(self) -> None:
        """Given accepted Clients; When bindings fail; Then unwind Clients before the runner."""
        with patch("relay_engine.application.client_runtime.DeliveryBindings",
                   side_effect=RuntimeError("binding defect")), self.assertRaises(RuntimeError):
            async with open_client_runtime(
                self.config, secrets=self.secrets, registry=self.registry,
            ):
                self.fail("binding failure reached caller")
        self.assert_released(("1", "0"))

    async def test_continues_cleanup_when_client_close_fails(self) -> None:
        """Given a failing close; When exiting; Then close others and preserve the error."""
        failure = RuntimeError("close defect")
        with self.assertRaises(RuntimeError) as raised:
            async with open_client_runtime(
                self.config, secrets=self.secrets, registry=self.registry,
            ):
                self.factory.clients[-1].close_error = failure
        self.assertIs(raised.exception, failure)
        self.assert_released(("1", "0"))

    async def test_drains_cleanup_when_repeatedly_cancelled(self) -> None:
        """Given a blocked close; When repeatedly cancelling exit; Then drain before release."""
        context = open_client_runtime(self.config, secrets=self.secrets, registry=self.registry)
        await context.__aenter__()
        client = self.factory.clients[-1]
        client.close_gate = asyncio.Event()
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        await client.close_started.wait()
        try:
            await self.assert_draining(closing)
        finally:
            client.close_gate.set()
            outcomes = await asyncio.gather(closing, return_exceptions=True)
        self.assertIsInstance(outcomes[0], asyncio.CancelledError)
        self.assert_released(("1", "0"))

    async def test_holds_guard_when_physical_runner_job_is_active(self) -> None:
        """Given physical work; When closing; Then retain logging protection through drain."""
        context = open_client_runtime(self.config, secrets=self.secrets, registry=self.registry)
        await context.__aenter__()
        operation = BlockingOperation(fails=True)
        sending = asyncio.create_task(self.runners[0].run(operation))
        await operation.entered.wait()
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await self.runners[0].close_started.wait()
            await self.assert_draining(closing)
        finally:
            operation.release.set()
            outcomes = await asyncio.gather(sending, closing, return_exceptions=True)
        self.assertIsInstance(outcomes[0], LookupError)
        self.assertIsInstance(outcomes[1], asyncio.CancelledError)
        self.assert_released(("1", "0"))

    async def test_imports_cold_when_sdk_is_unavailable(self) -> None:
        """Given a blocked SDK import; When using a supplied registry; Then stay cold."""
        process = await asyncio.to_thread(subprocess.run, [sys.executable, "-c",
            "import sys; sys.modules['apprise'] = None; "
            "from tests.application.client_runtime_fixture import cold_import_probe; "
            "cold_import_probe()"], capture_output=True, text=True, check=False,
            env={"PYTHONPATH": "src"})
        self.assertEqual(process.returncode, 0, process.stderr)

    async def test_creates_no_database_when_storage_path_is_configured(self) -> None:
        """Given an absent SQLite path; When opening Clients; Then leave storage untouched."""
        with TemporaryDirectory() as directory:
            database = Path(directory) / "absent.db"
            config = self.config.model_copy(update={
                "storage": self.config.storage.model_copy(update={"sqlite_path": str(database)}),
            })
            async with open_client_runtime(config, secrets=self.secrets, registry=self.registry):
                self.assertFalse(database.exists())
            self.assertFalse(database.exists())

    async def test_rejects_lease_when_equal_to_timeout_plus_margin(self) -> None:
        """Given a lease at the strict boundary; When opening; Then reject before caller work."""
        second = self.config.clients[1].model_copy(update={"options": {"timeout_seconds": 30}})
        config = self.config.model_copy(update={"clients": (self.config.clients[0], second)})
        with self.assertRaises(ValueConstraintError):
            async with open_client_runtime(
                config, secrets=self.secrets, registry=self.registry,
                settings=DispatchSettings(lease_seconds=35),
            ):
                self.fail("unsafe lease must precede caller work")

        self.assert_released(("1", "0"))

    async def test_preserves_binding_when_original_destination_is_mutated(self) -> None:
        """Given an open runtime; When config is mutated; Then preserve historical binding."""
        candidate, snapshot = candidate_and_snapshot(self.config)
        async with open_client_runtime(
            self.config, secrets=self.secrets, registry=self.registry, client_ids=("first",),
        ) as runtime:
            self.config.targets[0].destination["url_env"] = "REDIRECTED"
            client = await runtime.bindings.validate_candidate(candidate, snapshot)
            self.assertIs(client, runtime.clients["first"])
            self.assertEqual(self.factory.clients[0].validations, [{"url_env": "FIRST_URL"}])
