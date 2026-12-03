import asyncio
from contextlib import nullcontext
from unittest.mock import patch

from relay_engine.application.matrix_identity_deletion import delete_identity
from relay_engine.application.runtime import Runtime
from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_deletion import MatrixDeletionPlan, MatrixIdentityDeletion
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.runtime_files import OwnerFiles
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.dispatcher_fixture import turn
from tests.application.matrix_registry_wiring_fixture import MatrixRegistryWiringFixture
from tests.application.polling_fixture import GatedScheduler


class UnexpectedConfirmation:
    async def confirm_deletion(self, plan: MatrixDeletionPlan) -> bool:
        raise AssertionError("live instance reached deletion confirmation")


class MatrixRuntimeOwnershipTests(MatrixRegistryWiringFixture):
    async def start(self, runtime: Runtime, scheduler: GatedScheduler) -> asyncio.Task[None]:
        running = asyncio.create_task(runtime.run())
        started = asyncio.create_task(scheduler.started.wait())
        try:
            async with asyncio.timeout(5):
                await asyncio.wait((running, started), return_when=asyncio.FIRST_COMPLETED)
                if running.done():
                    running.result()
                await started
        except (asyncio.CancelledError, TimeoutError, RuntimeError):
            runtime.stop()
            await running
            raise
        finally:
            started.cancel()
            await asyncio.gather(started, return_exceptions=True)
        return running

    async def test_blocks_root_exclusion_when_live_runtime_has_zero_clients(self) -> None:
        # Given
        self.config = self.config.model_copy(update={
            "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.write_config()
        scheduler = GatedScheduler()
        runtime = Runtime(self.config_path)
        # When
        with patch("relay_engine.application.streaming.ApsPollingScheduler",
                   return_value=scheduler):
            running = await self.start(runtime, scheduler)
            try:
                # Then
                with (self.assertRaises(MatrixStorageError) as raised,
                      open_matrix_root(MatrixStorageLayout(self.base), exclusive=True)):
                    self.fail("live zero-client Runtime released Matrix root")
                self.assertEqual(raised.exception.reason, "locked")
            finally:
                runtime.stop()
                await running
        with open_matrix_root(MatrixStorageLayout(self.base), exclusive=True):
            self.assertTrue(scheduler.closed)

    async def test_blocks_delete_inbox_when_live_config_later_gains_matrix(self) -> None:
        # Given
        original = self.config
        self.config = self.config.model_copy(update={
            "matrix": None, "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.write_config()
        scheduler = GatedScheduler()
        runtime = Runtime(self.config_path)
        with patch("relay_engine.application.streaming.ApsPollingScheduler",
                   return_value=scheduler):
            running = await self.start(runtime, scheduler)
            try:
                self.config = original
                self.write_config()
                # When / Then
                with (patch("relay_engine.application.matrix_identity_deletion.stopped_controller",
                            return_value=nullcontext()),
                      self.assertRaises(RuntimeStateError) as raised):
                    await delete_identity(MatrixIdentityDeletion(
                        self.config_path, parse_matrix_client_id(self.client_id),
                    ), UnexpectedConfirmation())
                self.assertEqual(raised.exception.category, "ownership")
            finally:
                runtime.stop()
                await running

    async def test_retains_root_and_inbox_when_sdk_cleanup_is_repeatedly_cancelled(self) -> None:
        # Given
        self.config = self.config.model_copy(update={"sources": (), "routes": ()})
        self.write_config()
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixClient.aclose

        async def close(client: MatrixClient) -> None:
            entered.set()
            await release.wait()
            await original(client)

        scheduler = GatedScheduler()
        runtime = Runtime(self.config_path)
        with (patch("relay_engine.application.streaming.ApsPollingScheduler",
                    return_value=scheduler),
              patch.object(MatrixClient, "aclose", close)):
            running = await self.start(runtime, scheduler)
            # When
            running.cancel()
            await asyncio.wait_for(entered.wait(), 5)
            try:
                for _ in range(3):
                    running.cancel()
                    await turn()
                    # Then
                    with (self.assertRaises(MatrixStorageError),
                          open_matrix_root(MatrixStorageLayout(self.base), exclusive=True)):
                        self.fail("root released before SDK drain")
                    with self.assertRaises(RuntimeStateError):
                        async with open_runtime_owner(self.database):
                            self.fail("inbox released before SDK drain")
                self.assertFalse(running.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await running
        with open_matrix_root(MatrixStorageLayout(self.base), exclusive=True):
            async with open_runtime_owner(self.database):
                self.assertTrue(scheduler.closed)

    async def test_reserves_root_and_inbox_when_registry_preflight_begins(self) -> None:
        # Given
        self.config = self.config.model_copy(update={
            "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.write_config()
        failure = ConfigurationError("synthetic", "preflight failed")

        def discover(registry: Registry) -> None:
            with (self.assertRaises(MatrixStorageError),
                  open_matrix_root(MatrixStorageLayout(self.base), exclusive=True)):
                self.fail("preflight ran before root ownership")
            contender = OwnerFiles(self.database)
            try:
                with self.assertRaises(BlockingIOError):
                    contender.acquire()
            finally:
                contender.close()
            self.assertFalse(self.database.exists())
            raise failure

        # When / Then
        with (patch.object(Registry, "discover", discover),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(self.config_path).run()
        self.assertIs(raised.exception, failure)

    async def test_rejects_without_preflight_when_root_exclusive_is_held(self) -> None:
        # Given
        self.write_config()
        # When / Then
        with (open_matrix_root(MatrixStorageLayout(self.base), exclusive=True),
              patch.object(Registry, "discover", side_effect=AssertionError("early preflight")),
              self.assertRaises(MatrixStorageError) as raised):
            await asyncio.wait_for(Runtime(self.config_path).run(), 5)
        self.assertEqual(raised.exception.reason, "locked")
        self.assertFalse(self.database.exists())

    async def test_rejects_without_preflight_when_non_matrix_inbox_owner_is_held(self) -> None:
        # Given
        self.config = self.config.model_copy(update={
            "matrix": None, "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.write_config()
        # When / Then
        async with open_runtime_owner(self.database):
            with (patch.object(Registry, "discover", side_effect=AssertionError("early preflight")),
                  self.assertRaises(RuntimeStateError) as raised):
                await asyncio.wait_for(Runtime(self.config_path).run(), 5)
        self.assertEqual(raised.exception.category, "ownership")
        self.assertFalse(self.database.exists())
