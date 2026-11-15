import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixOnboardingState,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources
from relay_engine.infrastructure.matrix_onboarding_files import (
    MatrixOnboardingFiles,
    open_matrix_onboarding,
    read_matrix_credentials,
)
from relay_engine.infrastructure.matrix_onboarding_tofu import MatrixTofuSession
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.blocking_fixture import turn
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture
from tests.manual.matrix_onboarding_nio import matrix_peer


class FalsyCleanupFatal(RuntimeError):
    def __bool__(self) -> bool:
        return False


class MatrixOnboardingCompletionLifecycleTests(MatrixOnboardingCompletionFixture):
    async def test_holds_nonready_and_lock_when_verified_resources_are_still_draining(self) -> None:
        """Given committed TOFU; When physical close waits; Then ready and unlock must wait."""
        self.completion_prompts.release.clear()
        task = asyncio.create_task(self.complete())
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixResources.close

        async def close(resources: MatrixResources) -> None:
            entered.set()
            await release.wait()
            await original(resources)

        try:
            async with asyncio.timeout(10):
                await self.completion_prompts.displayed.wait()
            with patch.object(MatrixResources, "close", close):
                self.completion_prompts.release.set()
                async with asyncio.timeout(10):
                    await entered.wait()
                self.assertIsInstance(self.state(), MatrixVerifying)
                with (self.assertRaises(MatrixOnboardingError) as locked,
                      open_matrix_onboarding(self.credentials, self.crypto)):
                    self.fail("Cleanup cannot release the credential lock")
                self.assertEqual(locked.exception.reason, "locked")
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertIsInstance(self.state(), MatrixVerifying)
            with open_matrix_onboarding(self.credentials, self.crypto):
                self.assertTrue(task.done())
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_preserves_fatal_identity_when_cleanup_fails_during_cancellation(self) -> None:
        """Given a falsy fatal in physical cleanup; When canceled; Then preserve that fatal."""
        self.completion_prompts.release.clear()
        task = asyncio.create_task(self.complete())
        original = MatrixResources.close
        fatal = FalsyCleanupFatal("test-only-fatal")
        entered, release = asyncio.Event(), asyncio.Event()
        native = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            baseline = await native(session, initialize=initialize)
            if not initialize:
                entered.set()
                await release.wait()
            return baseline

        async def close(resources: MatrixResources) -> None:
            await original(resources)
            raise fatal

        try:
            async with asyncio.timeout(10):
                await self.completion_prompts.displayed.wait()
            with (patch.object(MatrixResources, "close", close),
                  patch.object(MatrixTofuSession, "coverage", coverage)):
                self.completion_prompts.release.set()
                async with asyncio.timeout(3):
                    await entered.wait()
                task.cancel()
                with self.assertRaises(FalsyCleanupFatal) as raised:
                    await task
            self.assertIs(raised.exception, fatal)
            self.assertIsInstance(self.state(), MatrixVerifying)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_keeps_verifying_when_fresh_authorized_coverage_has_not_returned(self) -> None:
        """Given full-room trust; When final coverage waits; Then do not publish ready early."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            reports = await original(session, initialize=initialize)
            if not initialize:
                entered.set()
                await release.wait()
            return reports

        with patch.object(MatrixTofuSession, "coverage", coverage):
            task = asyncio.create_task(self.complete())
            try:
                async with asyncio.timeout(10):
                    await entered.wait()
                self.assertIsInstance(self.state(), MatrixVerifying)
                self.assertFalse(task.done())
                release.set()
                await task
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_preserves_first_fatal_when_body_and_physical_cleanup_both_fail(self) -> None:
        """Given a falsy body fatal; When cleanup also fails; Then preserve the first identity."""
        self.completion_prompts.release.clear()
        task = asyncio.create_task(self.complete())
        original = MatrixResources.close
        first, second = FalsyCleanupFatal("first"), FalsyCleanupFatal("second")

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            raise first

        async def close(resources: MatrixResources) -> None:
            await original(resources)
            raise second

        try:
            async with asyncio.timeout(3):
                await self.completion_prompts.displayed.wait()
            with (patch.object(MatrixTofuSession, "coverage", coverage),
                  patch.object(MatrixResources, "close", close)):
                self.completion_prompts.release.set()
                with self.assertRaises(FalsyCleanupFatal) as raised:
                    await task
            self.assertIs(raised.exception, first)
            self.assertIsInstance(self.state(), MatrixProvisioning)
        finally:
            self.completion_prompts.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_preserves_cleanup_fatal_when_verifying_checkpoint_write_fails(self) -> None:
        """Given a committed baseline; When checkpoint and cleanup fail; Then retain the fatal."""
        checkpoint_failed = False
        fatal = FalsyCleanupFatal("post-checkpoint-cleanup")
        original_write = MatrixOnboardingFiles.write
        original_close = MatrixResources.close

        def write(files: MatrixOnboardingFiles, state: MatrixOnboardingState) -> None:
            nonlocal checkpoint_failed
            if isinstance(state, MatrixVerifying) and state.schema_version == 2:
                checkpoint_failed = True
                raise MatrixOnboardingError("filesystem")
            original_write(files, state)

        async def close(resources: MatrixResources) -> None:
            await original_close(resources)
            if checkpoint_failed:
                raise fatal

        with (patch.object(MatrixOnboardingFiles, "write", write),
              patch.object(MatrixResources, "close", close),
              self.assertRaises(FalsyCleanupFatal) as raised):
            await self.complete()

        self.assertTrue(checkpoint_failed)
        self.assertIs(raised.exception, fatal)
        retained = self.state()
        assert isinstance(retained, MatrixProvisioning) and retained.room_id is not None
        self.assertEqual(retained.schema_version, 2)
        with self.assertRaises(MatrixOnboardingError) as unavailable:
            read_matrix_credentials(self.credentials)
        self.assertEqual(unavailable.exception.reason, "not_ready")
        with open_matrix_state(retained.connection(), self.crypto) as state:
            baseline = read_room_tofu(state.attach_store(), retained.room_id)
            assert baseline is not None
            self.assertEqual({(device.user_id, device.device_id) for device in baseline.devices},
                             set(self.peers))
            self.assertEqual(set(baseline.joined_users),
                             {retained.user_id} | {user for user, _ in self.peers})
        self.assert_passive()

    async def test_retains_nonready_when_ready_file_publication_fails(self) -> None:
        """Given complete room trust; When the ready write fails; Then return no ready result."""
        original = MatrixOnboardingFiles.write

        def write(files: MatrixOnboardingFiles, state: MatrixOnboardingState) -> None:
            if isinstance(state, MatrixReady):
                raise MatrixOnboardingError("filesystem")
            original(files, state)

        with (patch.object(MatrixOnboardingFiles, "write", write),
              self.assertRaises(MatrixOnboardingError)):
            await self.complete()

        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assert_passive()

    async def test_withdraws_ready_when_resume_discovers_changed_signed_device_keys(self) -> None:
        """Given ready trust; When a peer changes signed keys; Then resume withdraws ready."""
        ready = await self.complete()
        remote = next(iter(self.peers.values()))
        pair = remote.identity.user_id, remote.identity.device_id
        self.server.one_time_keys[pair] = {}
        async with matrix_peer(self.server, remote.identity, self.root / "replacement"):
            with self.assertRaises(MatrixSessionError):
                await self.complete(resume=True)

        retained = self.state()
        self.assertIsInstance(retained, MatrixVerifying)
        self.assertEqual(retained.model_dump(exclude={"phase"}),
                         ready.model_dump(exclude={"phase"}))
        self.assertEqual(self.server.login_count, 1)
