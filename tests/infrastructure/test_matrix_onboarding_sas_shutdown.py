import asyncio
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import ClientSession

from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
    MatrixVerificationError,
)
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_onboarding_sas_resources import (
    MatrixSasSession,
    onboarding_sas_session,
)
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.application.blocking_fixture import turn


class FalsySasFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


class UnusedPrompts:
    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        raise AssertionError("lifecycle probe must not start SAS")

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        raise AssertionError("lifecycle probe must not fabricate SAS proof")


class MatrixOnboardingSasShutdownTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(
            prefix="matrix-sas-shutdown-", dir="runtime",
        ))).absolute()
        self.crypto = self.root / "crypto"
        self.credentials = self.root / "onboarding" / "credentials.json"
        self.connection = MatrixConnection(
            "https://matrix.example.org", "@local:example.org", "LOCAL",
            "fixture-token", "fixture-pickle-key-" * 3,
        )
        self.settings = MatrixOperatorSettings(
            MatrixOptions(crypto_store_path=str(self.crypto)), self.connection,
        )
        with create_matrix_state(self.connection, self.crypto):
            pass
        self.device = MatrixVerificationDevice("@peer:example.org", "PEER", "ed", "curve")

    def assert_locked(self) -> None:
        with self.assertRaises(MatrixSessionError), open_matrix_state(self.connection, self.crypto):
            self.fail("crypto ownership released before physical drain")
        with (
            self.assertRaises(MatrixOnboardingError),
            open_matrix_onboarding(self.credentials, self.crypto),
        ):
            self.fail("onboarding ownership released before physical drain")

    async def check_driver(
        self, first: Exception, tail: Exception | None, expected: Exception,
    ) -> None:
        async def exercise(pump_first: bool, interruptions: int) -> None:
            started, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            sessions: list[MatrixSasSession] = []

            async def finish() -> None:
                await started.wait()
                raise first

            async def physical_tail() -> None:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    draining.set()
                    await release.wait()
                    if tail is not None:
                        raise tail

            async def interaction(
                device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
            ) -> None:
                await (physical_tail() if pump_first else finish())

            async def operation() -> None:
                with open_matrix_onboarding(self.credentials, self.crypto):
                    async with onboarding_sas_session(
                        self.settings, "!room:example.org",
                    ) as session:
                        sessions.append(session)
                        with (
                            patch.object(session.driver, "_interact", interaction),
                            patch.object(session.driver, "_pump", finish if pump_first
                                         else physical_tail),
                        ):
                            await session.driver.verify(self.device, UnusedPrompts())

            task = asyncio.create_task(operation())
            try:
                async with asyncio.timeout(3):
                    await draining.wait()
                    for index in range(interruptions):
                        task.cancel(f"parent-{index}")
                        await turn()
                    self.assertFalse(task.done())
                    self.assert_locked()
                    self.assertIsNotNone(sessions[0].client.intended)
                    release.set()
                    result, = await asyncio.gather(task, return_exceptions=True)
                self.assertIs(result, expected)
                self.assertIsNone(sessions[0].client.intended)
                self.assertIsNone(sessions[0].client.transaction_id)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)

        for pump_first in (False, True):
            for interruptions in (0, 2):
                with self.subTest(pump_first=pump_first, interruptions=interruptions):
                    await exercise(pump_first, interruptions)

    async def test_preserves_drain_fault_when_other_child_rejects(self) -> None:
        """Given rejection; When either child fails during drain; Then surface its exact fatal."""
        rejection = MatrixVerificationError("rejected")
        fatal = FalsySasFault("child physical drain failed")

        await self.check_driver(rejection, fatal, fatal)

    async def test_preserves_first_fatal_when_later_fault_and_parent_cancels_arrive(self) -> None:
        """Given a falsy first fatal; When drain also fails and is cancelled; Then retain first."""
        first, later = FalsySasFault("first child fault"), RuntimeError("later child fault")

        await self.check_driver(first, later, first)

    async def test_preserves_rejection_when_drain_has_no_unexpected_fault(self) -> None:
        """Given rejection; When drain has only known failures; Then retain rejection."""
        rejection = MatrixVerificationError("rejected")

        for tail in (None, MatrixSessionError("transient")):
            with self.subTest(tail=type(tail)):
                await self.check_driver(rejection, tail, rejection)

    async def check_resources(
        self, primary: Exception, cleanup: Exception | None, expected: Exception,
    ) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        sessions: list[MatrixSasSession] = []

        async def operation() -> None:
            with ExitStack() as patches, open_matrix_onboarding(self.credentials, self.crypto):
                async with onboarding_sas_session(self.settings, "!room:example.org") as session:
                    sessions.append(session)
                    session.client.client_session = ClientSession()
                    original = session.client.close

                    async def close() -> None:
                        entered.set()
                        await release.wait()
                        await original()
                        if cleanup is not None:
                            raise cleanup

                    patches.enter_context(patch.object(session.client, "close", close))
                    raise primary

        task = asyncio.create_task(operation())
        try:
            async with asyncio.timeout(3):
                await entered.wait()
                for index in range(2):
                    task.cancel(f"cleanup-parent-{index}")
                    await turn()
                self.assertFalse(task.done())
                self.assert_locked()
                http = sessions[0].client.client_session
                assert http is not None
                self.assertFalse(http.closed)
                release.set()
                result, = await asyncio.gather(task, return_exceptions=True)
            self.assertIs(result, expected)
            self.assertTrue(http.closed)
            with open_matrix_state(self.connection, self.crypto):
                pass
            with open_matrix_onboarding(self.credentials, self.crypto):
                pass
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_surfaces_cleanup_fatal_when_body_rejects(self) -> None:
        """Given rejection; When physical close raises a fatal; Then do not hide cleanup failure."""
        fatal = FalsySasFault("HTTP physical close fault")

        await self.check_resources(MatrixVerificationError("rejected"), fatal, fatal)

    async def test_preserves_body_fatal_when_cleanup_and_repeated_cancellation_follow(self) -> None:
        """Given a falsy body fatal; When cleanup fails under cancellation; Then first wins."""
        first, later = FalsySasFault("first body fault"), RuntimeError("later close fault")

        await self.check_resources(first, later, first)

    async def test_preserves_rejection_when_close_has_no_unexpected_fault(self) -> None:
        """Given rejection; When close is interrupted without a fatal; Then retain rejection."""
        rejection = MatrixVerificationError("rejected")

        for cleanup in (None, MatrixSessionError("transient")):
            with self.subTest(cleanup=type(cleanup)):
                await self.check_resources(rejection, cleanup, rejection)

    async def test_retains_crypto_lock_when_http_close_fails_before_physical_drain(self) -> None:
        """Given live HTTP; When close fails before drain; Then surface fatal and retain crypto."""
        fatal = FalsySasFault("HTTP remains live")
        async with ClientSession() as http:
            with open_matrix_onboarding(self.credentials, self.crypto), ExitStack() as patches:
                try:
                    with self.assertRaises(FalsySasFault) as raised:
                        async with onboarding_sas_session(
                            self.settings, "!room:example.org",
                        ) as session:
                            session.client.client_session = http

                            async def close() -> None:
                                raise fatal

                            patches.enter_context(patch.object(session.client, "close", close))
                            raise MatrixVerificationError("rejected")
                    self.assertIs(raised.exception, fatal)
                    self.assertFalse(http.closed)
                    self.assert_locked()
                finally:
                    await http.close()
                    session.state.close()
