import asyncio

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_sas_completion_fixture import (
    MatrixOnboardingSasCompletionFixture,
)
from tests.manual.matrix_onboarding_nio import matrix_peer


class MatrixOnboardingSasCompletionTests(MatrixOnboardingSasCompletionFixture):
    async def test_reuses_native_pins_when_default_sas_ready_is_resumed(self) -> None:
        """Given native completion; When mode-free resume revalidates; Then no TOFU or new SAS."""
        ready = await self.complete()
        self.assertEqual(ready.schema_version, 1)
        inode = (self.crypto / "crypto.db").stat().st_ino
        with open_matrix_state(ready.connection(), self.crypto) as state:
            identity = state.identity
            store = state.attach_store()
            pins = tuple(store.read_pin(*pair) for pair in self.peers)
            self.assertTrue(all(pin is not None and not pin.revoked for pin in pins))
            self.assertIsNone(read_room_tofu(store, ready.room_id))
        records = tuple(self.server.verification_records)
        self.sas_prompts.prepared.clear()

        repeated = await self.complete(resume=True)

        self.assertEqual(repeated, ready)
        self.assertEqual(tuple(self.server.verification_records), records)
        self.assertEqual(self.sas_prompts.prepared, [])
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertEqual(tuple(state.attach_store().read_pin(*pair) for pair in self.peers),
                             pins)
        self.assertEqual(self.server.login_count, 1)

    async def test_preserves_native_pin_when_ready_peer_presents_replacement_keys(self) -> None:
        """Given SAS-ready trust; When signed peer keys change; Then withdraw ready, not re-pin."""
        ready = await self.complete()
        peer = next(iter(self.peers.values()))
        pair = peer.identity.user_id, peer.identity.device_id
        with open_matrix_state(ready.connection(), self.crypto) as state:
            pin = state.attach_store().read_pin(*pair)
        self.server.one_time_keys[pair] = {}
        records = tuple(self.server.verification_records)

        async with matrix_peer(self.server, peer.identity, self.root / "replacement"):
            with self.assertRaises(MatrixSessionError):
                await self.complete(resume=True)

        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assertEqual(self.state().schema_version, 1)
        self.assertEqual(tuple(self.server.verification_records), records)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.attach_store().read_pin(*pair), pin)

    async def test_preserves_revocation_when_sas_resume_has_no_affirmative(self) -> None:
        """Given a revoked v1 manual pin; When fresh SAS is rejected; Then never reuse or revive it.
        """
        retained = await self.login(trust_mode="sas")
        pair = next(iter(self.peers))
        peer = self.peers[pair]
        with open_matrix_state(retained.connection(), self.crypto) as state:
            store = state.attach_store()
            device = OlmDevice(*pair, peer.peer.identity_keys)
            store.pin_device(device)
            store.revoke_pin(device)
            revoked = store.read_pin(*pair)
        self.sas_prompts.decision = "reject"
        self.sas_prompts.prepared.clear()

        with self.assertRaises(MatrixVerificationError) as raised:
            await self.complete(resume=True)

        self.assertEqual(raised.exception.reason, "rejected")
        self.assertEqual(self.sas_prompts.prepared, [pair])
        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assertEqual(self.state().schema_version, 1)
        with open_matrix_state(retained.connection(), self.crypto) as state:
            store = state.attach_store()
            self.assertEqual(store.read_pin(*pair), revoked)
            self.assertFalse(store.is_device_verified(store.load_device_keys()[pair[0]][pair[1]]))

    async def test_stays_verifying_when_human_confirmation_is_interrupted(self) -> None:
        """Given a gated human SAS comparison; When canceled; Then no TOFU fallback or ready."""
        self.sas_prompts.confirm_release.clear()
        task = asyncio.create_task(self.complete())
        try:
            async with asyncio.timeout(10):
                await self.sas_prompts.comparing.wait()
            self.assertIsInstance(self.state(), MatrixVerifying)
            self.assertEqual(self.state().schema_version, 1)

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

            retained = self.state()
            assert isinstance(retained, MatrixVerifying)
            with open_matrix_state(retained.connection(), self.crypto) as state:
                store = state.attach_store()
                self.assertIsNone(read_room_tofu(store, retained.room_id))
                self.assertTrue(all(store.read_pin(*pair) is None for pair in self.peers))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
