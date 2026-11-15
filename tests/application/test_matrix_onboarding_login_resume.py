import asyncio
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_login_fixture import MatrixOnboardingLoginFixture
from tests.manual.matrix_state import MatrixFault, MatrixIdentity


class MatrixOnboardingLoginResumeTests(MatrixOnboardingLoginFixture):
    async def test_resumes_exact_keys_when_accepted_upload_ack_is_lost(self) -> None:
        """Given an accepted upload without ACK; When resuming; Then reuse keys and credentials."""
        original = self.server.keys.upload

        async def lose_ack(request: web.Request, identity: MatrixIdentity) -> web.Response:
            await original(request, identity)
            assert request.transport is not None
            request.transport.abort()
            return web.Response(status=500)

        with (patch.object(self.server.keys, "upload", lose_ack),
              self.assertRaises(MatrixSessionError)):
            await self.login()
        retained = self.state()
        assert isinstance(retained, MatrixProvisioning)
        with open_matrix_state(retained.connection(), self.crypto) as local:
            before = local.identity
        pair = (retained.user_id, retained.device_id)
        remote_one_time_keys = dict(self.server.one_time_keys[pair])
        self.prompts.calls.clear()
        result = await self.login(resume=True)
        with open_matrix_state(result.connection(), self.crypto) as local:
            self.assertEqual(local.identity, before)
        self.assertEqual(result.connection(), retained.connection())
        self.assertEqual(
            {key: self.server.one_time_keys[pair][key] for key in remote_one_time_keys},
            remote_one_time_keys,
        )
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(self.server.login_attempt_count, 1)
        remote = self.server.device_keys[(result.user_id, result.device_id)]
        self.assertEqual((before.ed25519, before.curve25519),
                         (remote.keys[f"ed25519:{result.device_id}"],
                          remote.keys[f"curve25519:{result.device_id}"]))
        self.assert_no_sends()

    async def test_resumes_first_provision_when_room_prompt_was_interrupted(self) -> None:
        """Given login before room input; When resuming; Then no password or relogin occurs."""
        self.prompts.room_release.clear()
        task = asyncio.create_task(self.login())
        try:
            async with asyncio.timeout(3):
                await self.prompts.room_entered.wait()
            retained = self.state()
            self.assertIsInstance(retained, MatrixAuthenticated)
            self.assertFalse(self.crypto.exists())
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.prompts.room_release.set()
        self.prompts.calls.clear()
        result = await self.login(resume=True)
        self.assertEqual(result.pickle_key, retained.pickle_key)
        self.assertEqual(result.device_id, retained.device_id)
        self.assertEqual(result.access_token, retained.access_token)
        self.assertEqual(self.prompts.calls, ["room_id"])
        self.assertEqual(self.server.login_count, 1)
        self.assertIsInstance(self.state(), MatrixProvisioning)
        self.assert_no_sends()

    async def test_refuses_relogin_when_login_ack_is_uncertain(self) -> None:
        """Given login without ACK; When explicitly resuming; Then no second device exists."""
        self.server.onboarding_faults["login"] = MatrixFault(disconnect=True)
        with self.assertRaises(MatrixSessionError):
            await self.login()
        retained = self.state()
        self.assertIsInstance(retained, MatrixLoginPending)
        count = self.server.request_count
        with self.assertRaises(MatrixOnboardingError):
            await self.login(resume=True)
        self.assertEqual(self.server.request_count, count)
        self.assertEqual(self.state(), retained)
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(len(self.server.identities), 1)
        self.assertFalse(self.crypto.exists())

    async def test_withdraws_ready_when_revalidation_is_still_in_flight(self) -> None:
        """Given a ready checkpoint; When resuming revalidation; Then durable ready is withdrawn."""
        previous = await self.login()
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            previous = MatrixVerifying.model_validate({
                **previous.model_dump(), "phase": "verifying",
            })
            files.write(previous)
            files.write(MatrixReady.model_validate({**previous.model_dump(), "phase": "ready"}))
        fault = MatrixFault(hold=True, status=401)
        self.server.faults["whoami"] = fault
        self.prompts.calls.clear()
        task = asyncio.create_task(self.login(resume=True))
        try:
            async with asyncio.timeout(3):
                await fault.entered.wait()
            self.assertEqual(self.state(), previous)
        finally:
            fault.release.set()
            with self.assertRaises(MatrixSessionError):
                await task
        self.assertEqual(self.state(), previous)
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual(self.server.login_count, 1)
        self.assert_no_sends()

    async def test_revalidates_retained_identity_when_verifying_is_resumed(self) -> None:
        """Given verifying state; When resuming; Then authenticate the same engine store."""
        previous = await self.login()
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            previous = MatrixVerifying.model_validate({
                **previous.model_dump(), "phase": "verifying",
            })
            files.write(previous)
        self.server.records.clear()
        self.prompts.calls.clear()
        result = await self.login(resume=True)
        self.assertEqual(result, previous)
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual([record.kind for record in self.server.records], ["whoami", "query"])
        self.assertEqual(self.server.login_count, 1)
        self.assert_no_sends()

    async def test_refuses_implicit_resume_when_state_already_exists(self) -> None:
        """Given verifying state; When resume is omitted; Then preserve state without HTTP."""
        previous = await self.login()
        count = self.server.request_count
        self.prompts.calls.clear()
        with self.assertRaises(MatrixOnboardingError):
            await self.login()
        self.assertEqual(self.state(), previous)
        self.assertEqual(self.server.request_count, count)
        self.assertEqual(self.prompts.calls, [])
