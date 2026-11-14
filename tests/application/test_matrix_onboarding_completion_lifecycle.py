import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixOnboardingState,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.domain.matrix_operations import MatrixDeviceReport
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources
from relay_engine.infrastructure.matrix_onboarding_files import (
    MatrixOnboardingFiles,
    open_matrix_onboarding,
)
from relay_engine.infrastructure.matrix_onboarding_sas_resources import MatrixSasSession
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture
from tests.manual.matrix_onboarding_nio import matrix_peer


class FalsyCleanupFatal(RuntimeError):
    def __bool__(self) -> bool:
        return False


class MatrixOnboardingCompletionLifecycleTests(MatrixOnboardingCompletionFixture):
    async def test_holds_nonready_and_lock_when_verified_resources_are_still_draining(self) -> None:
        """Given completed SAS; When physical close waits; Then ready and unlock must wait."""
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
                task.cancel()
                task.cancel()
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

        async def close(resources: MatrixResources) -> None:
            await original(resources)
            raise fatal

        try:
            async with asyncio.timeout(10):
                await self.completion_prompts.displayed.wait()
            with patch.object(MatrixResources, "close", close):
                task.cancel()
                with self.assertRaises(FalsyCleanupFatal) as raised:
                    await task
            self.assertIs(raised.exception, fatal)
            self.assertIsInstance(self.state(), MatrixVerifying)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_keeps_verifying_when_fresh_authorized_coverage_has_not_returned(self) -> None:
        """Given real SAS trust; When final coverage waits; Then do not publish ready early."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixSasSession.coverage

        async def coverage(session: MatrixSasSession) -> tuple[MatrixDeviceReport, ...]:
            reports = await original(session)
            if all(report.authorized for report in reports):
                entered.set()
                await release.wait()
            return reports

        with patch.object(MatrixSasSession, "coverage", coverage):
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

    async def test_retains_nonready_when_ready_file_publication_fails(self) -> None:
        """Given complete native trust; When the ready write fails; Then return no ready result."""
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
