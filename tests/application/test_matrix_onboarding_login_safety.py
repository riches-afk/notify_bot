import asyncio
from dataclasses import replace
from pathlib import Path
from shutil import rmtree
from typing import Literal, assert_never

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
)
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.blocking_fixture import turn
from tests.application.matrix_onboarding_login_fixture import MatrixOnboardingLoginFixture
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.manual.matrix_state import MatrixFault


def damage_crypto(path: Path, condition: Literal["missing", "partial", "corrupt"]) -> None:
    match condition:
        case "missing":
            rmtree(path)
        case "partial":
            (path / "crypto.db").write_bytes(b"")
        case "corrupt":
            (path / "crypto.db").write_bytes(b"not-a-sqlite-database")
        case unreachable:
            assert_never(unreachable)


class MatrixOnboardingLoginSafetyTests(MatrixOnboardingLoginFixture):
    async def test_refuses_network_when_requested_mxid_is_not_canonical(self) -> None:
        """Given malformed MXID; When onboarding; Then reject before discovery or passwords."""
        for user in ("sender", "sender:example.org", "@sender:bad/host", "@sender:[:::]"):
            with self.subTest(user=user), self.assertRaises(ValueConstraintError):
                self.prompts.user_id = user
                await self.login()
        self.assertEqual(self.prompts.calls, ["user_id"] * 4)
        self.assertEqual(self.server.request_count, 0)

    async def test_persists_pending_when_login_response_has_not_arrived(self) -> None:
        """Given a held login ACK; When login reaches HTTP; Then the uncertain marker exists."""
        fault = MatrixFault(hold=True)
        self.server.onboarding_faults["login"] = fault
        task = asyncio.create_task(self.login())
        try:
            async with asyncio.timeout(3):
                await fault.entered.wait()
            state = self.state()
            self.assertIsInstance(state, MatrixLoginPending)
            self.assertIsNone(state.device_id)
            self.assertIsNone(state.access_token)
            self.assertFalse(self.crypto.exists())
        finally:
            fault.release.set()
            await task

    async def test_refuses_resume_when_selected_binding_or_path_differs(self) -> None:
        """Given retained credentials; When changing selection or path; Then perform no HTTP."""
        retained = await self.login()
        count = self.server.request_count
        original = self.binding
        changed_options = original.options.model_copy(update={
            "crypto_store_path": str(self.root / "different-crypto"),
        })
        for binding in (replace(original, client_id=parse_matrix_client_id("42")),
                        replace(original, target_id="other"),
                        replace(original, options=changed_options)):
            self.binding = binding
            with self.assertRaises(MatrixOnboardingError):
                await self.login(resume=True)
        self.assertEqual(self.state(), retained)
        self.assertEqual(self.server.request_count, count)

    async def test_refuses_network_when_provisioning_store_is_damaged(self) -> None:
        """Given damaged provisioning state; When resuming; Then never regenerate its identity."""
        conditions: tuple[Literal["missing", "partial", "corrupt"], ...] = (
            "missing", "partial", "corrupt",
        )
        for condition in conditions:
            with self.subTest(condition=condition):
                self.crypto = self.root / condition
                self.credentials = self.root / f"{condition}.json"
                options = self.binding.options.model_copy(update={
                    "crypto_store_path": str(self.crypto),
                })
                self.binding = replace(self.binding, options=options)
                self.server.faults["upload"] = MatrixFault(status=500)
                with self.assertRaises(MatrixSessionError):
                    await self.login()
                retained = self.state()
                count = self.server.request_count
                damage_crypto(self.crypto, condition)
                with self.assertRaises(MatrixSessionError):
                    await self.login(resume=True)
                self.assertEqual(self.server.request_count, count)
                self.assertEqual(self.state(), retained)
        self.assert_no_sends()

    async def test_refuses_replacement_when_credentials_are_corrupt(self) -> None:
        """Given corrupt private JSON; When opening login ownership; Then no login is attempted."""
        with open_matrix_onboarding(self.credentials, self.crypto):
            pass
        self.credentials.touch(mode=0o600)
        self.credentials.write_bytes(b"{")
        with self.assertRaises(MatrixOnboardingError):
            await self.login()
        self.assertEqual(self.credentials.read_bytes(), b"{")
        self.assertEqual(self.server.request_count, 0)
        self.assertEqual(self.prompts.calls, [])

    async def test_refuses_creation_when_explicit_resume_has_no_credentials(self) -> None:
        """Given no retained state; When explicit resume is requested; Then never start a login."""
        with self.assertRaises(MatrixOnboardingError):
            await self.login(resume=True)
        self.assertEqual(self.server.request_count, 0)
        self.assertEqual(self.prompts.calls, [])

    async def test_holds_credentials_when_auth_http_cleanup_is_repeatedly_cancelled(self) -> None:
        """Given authenticated HTTP cleanup; When cancelled twice; Then retain durable login."""
        async with held_http_close() as gate:
            task = asyncio.create_task(self.login())
            try:
                async with asyncio.timeout(3):
                    await gate.entered.wait()
                retained = self.state()
                self.assertIsInstance(retained, MatrixAuthenticated)
                self.assertFalse(self.crypto.exists())
                for _ in range(2):
                    task.cancel()
                    await turn()
                    with (self.assertRaises(MatrixOnboardingError),
                          open_matrix_onboarding(self.credentials, self.crypto)):
                        self.fail("Onboarding ownership released before auth HTTP close")
                self.assertFalse(task.done())
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                gate.release.set()
                await asyncio.gather(task, return_exceptions=True)
        self.prompts.calls.clear()
        result = await self.login(resume=True)
        self.assertEqual(result.access_token, retained.access_token)
        self.assertEqual(result.device_id, retained.device_id)
        self.assertEqual(result.pickle_key, retained.pickle_key)
        self.assertEqual(self.prompts.calls, ["room_id"])
        self.assertEqual(self.server.login_count, 1)
        self.assert_no_sends()

    async def test_holds_both_locks_when_http_cleanup_is_repeatedly_cancelled(self) -> None:
        """Given live upload HTTP; When cleanup is cancelled twice; Then retain both locks."""
        fault = MatrixFault(hold=True)
        self.server.faults["upload"] = fault
        task = asyncio.create_task(self.login())
        try:
            async with asyncio.timeout(3):
                await fault.entered.wait()
            retained = self.state()
            assert retained.access_token is not None
            async with held_http_close() as gate:
                task.cancel("first")
                async with asyncio.timeout(3):
                    await gate.entered.wait()
                for _ in range(2):
                    task.cancel("again")
                    await turn()
                    with (self.assertRaises(MatrixOnboardingError),
                          open_matrix_onboarding(self.credentials, self.crypto)):
                        self.fail("Onboarding ownership released before HTTP close")
                    assert not isinstance(retained, MatrixLoginPending)
                    with self.assertRaises(MatrixSessionError):
                        open_matrix_state(retained.connection(), self.crypto)
                self.assertFalse(task.done())
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            with open_matrix_onboarding(self.credentials, self.crypto) as files:
                self.assertEqual(files.read(), retained)
            with open_matrix_state(retained.connection(), self.crypto):
                pass
        finally:
            fault.release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assert_no_sends()
