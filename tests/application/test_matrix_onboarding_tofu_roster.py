from typing import Literal, assert_never
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_tofu import MatrixTofuSession
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingTofuRosterTests(MatrixOnboardingCompletionFixture):
    async def refuse_final_roster_race(
        self, change: Literal["member_removed", "device_removed", "member_pinned"],
    ) -> None:
        original = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            baseline = await original(session, initialize=initialize)
            if initialize:
                match change:
                    case "member_removed":
                        self.server.members[next(iter(self.peers))[0]] = "leave"
                    case "device_removed":
                        self.server.hidden_devices.add(next(iter(self.peers)))
                    case "member_pinned":
                        await self.add_peer("newmember", "NEW")
                        peer = next(reversed(self.peers.values()))
                        session.state.attach_store().pin_device(OlmDevice(
                            peer.identity.user_id, peer.identity.device_id, peer.peer.identity_keys,
                        ))
                    case unreachable:
                        assert_never(unreachable)
            return baseline

        with (patch.object(MatrixTofuSession, "coverage", coverage),
              self.assertRaises(MatrixSessionError) as raised):
            await self.complete()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assert_passive()

    async def test_refuses_member_removal_when_final_refresh_follows_commit(self) -> None:
        """Given committed roster; When a member leaves during refresh; Then never publish ready."""
        await self.refuse_final_roster_race("member_removed")

    async def test_refuses_device_removal_when_final_refresh_follows_commit(self) -> None:
        """Given committed devices; When a device disappears during refresh; Then fail closed."""
        await self.refuse_final_roster_race("device_removed")

    async def test_refuses_pinned_new_member_when_final_refresh_follows_commit(self) -> None:
        """Given immutable room trust; When another pinned member joins; Then never expand it."""
        await self.refuse_final_roster_race("member_pinned")

    async def test_freezes_roster_when_joined_member_has_no_devices(self) -> None:
        """Given a silent joined member; When onboarding; Then retain it in the baseline."""
        silent = "@silent:fixture.invalid"
        self.server.members[silent] = "join"

        ready = await self.complete()

        with open_matrix_state(ready.connection(), self.crypto) as state:
            baseline = read_room_tofu(state.attach_store(), ready.room_id)
            assert baseline is not None
            self.assertIn(silent, baseline.joined_users)
        self.server.members[silent] = "leave"
        with self.assertRaises(MatrixSessionError):
            await self.complete(resume=True)

    async def test_rejects_new_device_when_final_refresh_follows_baseline_commit(self) -> None:
        """Given first-use trust; When a sibling appears before final refresh; Then reject it."""
        original = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            baseline = await original(session, initialize=initialize)
            if initialize:
                await self.add_peer("sender", "NEW")
            return baseline

        with (patch.object(MatrixTofuSession, "coverage", coverage),
              self.assertRaises(MatrixSessionError) as raised):
            await self.complete()

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)
        self.assertFalse(self.server.verification_records)
        self.assert_passive()

    async def test_rejects_departure_when_committed_room_is_resumed(self) -> None:
        """Given ready room trust; When a joined peer leaves; Then never shrink the baseline."""
        ready = await self.complete()
        self.server.members[next(iter(self.peers))[0]] = "leave"

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True)

        self.assertEqual(raised.exception.category, "permanent")
        retained = self.state()
        assert isinstance(retained, MatrixVerifying)
        self.assertEqual(retained.connection(), ready.connection())

    async def test_rejects_device_removal_when_committed_room_is_resumed(self) -> None:
        """Given ready devices; When a peer disappears on resume; Then never shrink trust."""
        await self.complete()
        self.server.hidden_devices.add(next(iter(self.peers)))

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True)

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)

    async def test_rejects_pinned_new_member_when_committed_room_is_resumed(self) -> None:
        """Given ready room trust; When a globally pinned member joins; Then retain the roster."""
        ready = await self.complete()
        await self.add_peer("newmember", "NEW")
        peer = next(reversed(self.peers.values()))
        with open_matrix_state(ready.connection(), self.crypto) as state:
            state.attach_store().pin_device(OlmDevice(
                peer.identity.user_id, peer.identity.device_id, peer.peer.identity_keys,
            ))

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True)

        self.assertEqual(raised.exception.category, "permanent")
        self.assertIsInstance(self.state(), MatrixVerifying)
