from typing import Literal, assert_never
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_tofu import MatrixTofuSession
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture
from tests.infrastructure.matrix_device_fixture import SignedDevice
from tests.manual.matrix_wire import DeviceKeys


class MatrixOnboardingTofuKeyTests(MatrixOnboardingCompletionFixture):
    async def reject_key_change(
        self, key: Literal["ed25519", "curve25519"], *, resume: bool,
    ) -> None:
        pair = next(iter(self.peers))
        original = SignedDevice(*pair)
        del original.payload["org.example.signed"]
        original.resign()
        self.server.device_keys[pair] = DeviceKeys.model_validate(original.payload)
        replacement = SignedDevice(*pair)
        del replacement.payload["org.example.signed"]
        match key:
            case "ed25519":
                replacement.keys[f"curve25519:{pair[1]}"] = original.keys[f"curve25519:{pair[1]}"]
                replacement.resign()
            case "curve25519":
                original.keys[f"curve25519:{pair[1]}"] = replacement.keys[f"curve25519:{pair[1]}"]
                original.resign()
                replacement = original
            case unreachable:
                assert_never(unreachable)
        changed = DeviceKeys.model_validate(replacement.payload)
        native = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            baseline = await native(session, initialize=initialize)
            if initialize:
                self.server.device_keys[pair] = changed
            return baseline

        if resume:
            await self.complete()
            self.server.device_keys[pair] = changed
            with self.assertRaises(MatrixSessionError) as raised:
                await self.complete(resume=True)
        else:
            with (patch.object(MatrixTofuSession, "coverage", coverage),
                  self.assertRaises(MatrixSessionError) as raised):
                await self.complete()

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assertEqual(self.server.login_count, 1)
        self.assert_passive()

    async def test_refuses_ed25519_change_when_sdk_could_skip_it_on_final_refresh(self) -> None:
        """Given committed keys; When only Ed25519 changes; Then raw-key comparison fails."""
        await self.reject_key_change("ed25519", resume=False)

    async def test_refuses_curve25519_change_when_final_refresh_is_signed(self) -> None:
        """Given committed keys; When only Curve25519 changes; Then no ready is published."""
        await self.reject_key_change("curve25519", resume=False)

    async def test_refuses_ed25519_change_when_ready_is_resumed(self) -> None:
        """Given ready trust; When Ed25519 alone changes; Then resume withdraws readiness."""
        await self.reject_key_change("ed25519", resume=True)

    async def test_refuses_curve25519_change_when_ready_is_resumed(self) -> None:
        """Given ready trust; When Curve25519 alone changes; Then resume withdraws readiness."""
        await self.reject_key_change("curve25519", resume=True)

    async def test_refuses_manual_retrust_when_immutable_room_keys_were_committed(self) -> None:
        """Given frozen room keys; When manually re-pinned; Then changed keys still fail resume."""
        ready = await self.complete()
        pair = next(iter(self.peers))
        replacement = SignedDevice(*pair)
        del replacement.payload["org.example.signed"]
        replacement.resign()
        changed = DeviceKeys.model_validate(replacement.payload)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            store = state.attach_store()
            store.revoke_pin(store.load_device_keys()[pair[0]][pair[1]])
            store.pin_device(OlmDevice(*pair, {
                "ed25519": changed.keys[f"ed25519:{pair[1]}"],
                "curve25519": changed.keys[f"curve25519:{pair[1]}"],
            }))
        self.server.device_keys[pair] = changed

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True)

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assert_passive()
