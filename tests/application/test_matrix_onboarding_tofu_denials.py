from typing import Literal, assert_never

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixProvisioning
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingTofuDenialTests(MatrixOnboardingCompletionFixture):
    async def refused_conversion(
        self, denial: Literal["revoked", "ignored", "blacklisted", "deleted"],
    ) -> None:
        retained = await self.login()
        assert isinstance(retained, MatrixProvisioning) and retained.room_id is not None
        self.credentials.write_text(retained.model_dump_json().replace(
            '"schema_version":2', '"schema_version":1',
        ))
        peer = next(iter(self.peers.values()))
        device = OlmDevice(peer.identity.user_id, peer.identity.device_id, peer.peer.identity_keys)
        with open_matrix_state(retained.connection(), self.crypto) as state:
            store = state.attach_store()
            store.save_device_keys({device.user_id: {device.device_id: device}})
            match denial:
                case "revoked":
                    store.pin_device(device)
                    store.revoke_pin(device)
                case "ignored":
                    store.ignore_device(device)
                case "blacklisted":
                    store.blacklist_device(device)
                case "deleted":
                    device.deleted = True
                    store.save_device_keys({device.user_id: {device.device_id: device}})
                case unreachable:
                    assert_never(unreachable)
            before = (device.trust_state, device.deleted, store.read_pin(device.user_id, device.id))

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixProvisioning)
        with open_matrix_state(retained.connection(), self.crypto) as state:
            store = state.attach_store()
            cached = store.load_device_keys()[device.user_id][device.id]
            self.assertEqual((cached.trust_state, cached.deleted,
                              store.read_pin(device.user_id, device.id)), before)
            self.assertIsNone(read_room_tofu(store, retained.room_id))
        self.assert_passive()

    async def test_preserves_revocation_when_legacy_conversion_is_explicit(self) -> None:
        """Given revoked trust; When converting legacy credentials; Then never re-enable it."""
        await self.refused_conversion("revoked")

    async def test_preserves_ignored_when_legacy_conversion_is_explicit(self) -> None:
        """Given an ignored SDK device; When converting; Then retain the operator denial."""
        await self.refused_conversion("ignored")

    async def test_preserves_blacklist_when_legacy_conversion_is_explicit(self) -> None:
        """Given a blacklisted SDK device; When converting; Then retain the operator denial."""
        await self.refused_conversion("blacklisted")

    async def test_preserves_deletion_when_legacy_conversion_is_explicit(self) -> None:
        """Given a deleted SDK device; When it reappears during conversion; Then refuse trust."""
        await self.refused_conversion("deleted")
