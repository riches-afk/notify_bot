from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_room_send_fixture import MatrixRoomSendFixture
from tests.infrastructure.matrix_session_fixture import pin_receiver
from tests.manual.matrix_peer import matrix_peer


class MatrixRoomSendTests(MatrixRoomSendFixture):
    async def test_blocks_when_an_already_pinned_new_user_joins_frozen_room(self) -> None:
        """Given a pinned outsider and frozen room; When sending after join; Then deny sharing."""
        identity = self.server.provision("outsider", "OUTSIDER")
        async with matrix_peer(self.server, identity, self.root / "outsider") as peer:
            self.server.members[identity.user_id] = "leave"
            self.pin_peer(identity, peer)
            self.freeze_room()
            self.server.members[identity.user_id] = "join"

            await self.assert_changed_room_blocked()

    async def test_blocks_when_a_pinned_new_device_joins_an_original_user(self) -> None:
        """Given a frozen receiver; When sending with its pinned new device; Then deny sharing."""
        self.freeze_room()
        identity = self.server.provision("receiver", "SECOND")
        async with matrix_peer(self.server, identity, self.root / "second") as peer:
            self.pin_peer(identity, peer)

            await self.assert_changed_room_blocked()

    async def test_blocks_when_a_member_leaves_but_another_recipient_remains(self) -> None:
        """Given two original peers; When sending after one leaves; Then deny despite valid pins."""
        identity = self.server.provision("remaining", "REMAINING")
        async with matrix_peer(self.server, identity, self.root / "remaining"):
            frozen = self.freeze_room()
            self.assertEqual(len(frozen.devices), 2)
            self.server.members[self.receiver_id.user_id] = "leave"
            self.assertEqual(len(self.room_observation().devices), 1)

            await self.assert_changed_room_blocked()

    async def test_blocks_when_same_id_replacement_keys_are_explicitly_re_pinned(self) -> None:
        """Given frozen keys and re-pinning; When sending replacement; Then deny sharing."""
        self.freeze_room()
        async with matrix_peer(
            self.server, self.receiver_id, self.root / "replacement",
        ) as replacement:
            self.assertTrue(all(replacement.identity_keys[key] != self.receiver.identity_keys[key]
                                for key in ("ed25519", "curve25519")))
            with open_matrix_state(self.connection, self.path) as state:
                state.attach_store().revoke_pin(self.receiver_device())
            pin_receiver(self.connection, self.path, replacement)

            await self.assert_changed_room_blocked()

    async def test_decrypts_and_retains_baseline_when_frozen_room_is_unchanged(self) -> None:
        """Given a frozen room; When sending; Then a native peer decrypts and reopen keeps trust."""
        frozen = self.freeze_room()
        with open_matrix_state(self.connection, self.path) as state:
            identity = state.identity

        await self.send()

        await self.assert_native_decryption(self.receiver)
        await self.session.aclose()
        with open_matrix_state(self.connection, self.path) as reopened:
            self.assertEqual(reopened.identity, identity)
            self.assertEqual(read_room_tofu(reopened.attach_store(), self.server.room_id), frozen)

    async def test_decrypts_when_manual_room_replacement_is_explicitly_re_pinned(self) -> None:
        """Given manual trust only; When sending re-pinned keys; Then a native peer decrypts."""
        async with matrix_peer(
            self.server, self.receiver_id, self.root / "replacement",
        ) as replacement:
            with open_matrix_state(self.connection, self.path) as state:
                self.assertIsNone(read_room_tofu(state.attach_store(), self.server.room_id))
                state.attach_store().revoke_pin(self.receiver_device())
            pin_receiver(self.connection, self.path, replacement)

            await self.send()

            await self.assert_native_decryption(replacement)
