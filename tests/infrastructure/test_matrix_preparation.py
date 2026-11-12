from dataclasses import replace
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix import MatrixMessage
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture, query_reply


class MatrixPreparationTests(MatrixSessionFixture):
    async def test_blocks_when_room_is_unencrypted(self) -> None:
        """Given plaintext room state; When sending; Then no room write is possible."""
        self.server.encrypted = False
        await self.assert_blocked()

    async def test_blocks_when_room_is_unknown(self) -> None:
        """Given an unknown opaque room; When sending; Then no room write is possible."""
        await self.assert_blocked(MatrixMessage("!unknown:fixture.invalid", "body", "tx"))

    async def test_blocks_when_room_algorithm_is_unsupported(self) -> None:
        """Given unsupported encryption; When sending; Then no room write is possible."""
        self.server.encryption_algorithm = "future.algorithm"
        await self.assert_blocked()

    async def test_blocks_when_sender_is_not_joined(self) -> None:
        """Given a departed sender; When sending; Then membership cannot authorize sharing."""
        self.server.members[self.connection.user_id] = "leave"
        await self.assert_blocked()

    async def test_blocks_when_joined_roster_omits_a_synced_member(self) -> None:
        """Given inconsistent fresh rosters; When sending; Then no partial fan-out is accepted."""
        def joined() -> web.Response:
            return web.json_response({"joined": {self.connection.user_id: {}}})

        with patch.object(self.server.events, "joined_members", joined):
            await self.assert_blocked()

    async def test_blocks_when_query_omits_requested_users(self) -> None:
        """Given an incomplete key response; When sending; Then cached keys cannot fill gaps."""
        with query_reply(self.server, {"device_keys": {}, "failures": {}}):
            await self.assert_blocked()

    async def test_blocks_when_query_has_server_failures(self) -> None:
        """Given failed federation results; When sending; Then no partial result is trusted."""
        with query_reply(self.server, {"device_keys": {}, "failures": {"remote": {}}}):
            await self.assert_blocked()

    async def test_blocks_when_fresh_query_hides_a_known_device(self) -> None:
        """Given trust but missing fresh keys; When sending; Then stale keys are unused."""
        self.server.hidden_devices.add((self.receiver_id.user_id, self.receiver_id.device_id))
        await self.assert_blocked()

    async def test_blocks_when_device_signature_is_invalid(self) -> None:
        """Given raw tampering; When sending; Then SDK cache acceptance cannot bypass signatures."""
        pair = (self.receiver_id.user_id, self.receiver_id.device_id)
        keys = self.server.device_keys[pair]
        self.server.device_keys[pair] = keys.model_copy(update={"algorithms": [
            *keys.algorithms, "tampered-signed-field",
        ]})
        await self.assert_blocked()

    async def test_blocks_when_pin_is_revoked(self) -> None:
        """Given explicit revocation; When sending; Then persisted SDK trust is insufficient."""
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().revoke_pin(self.receiver_device())
        await self.assert_blocked()

    async def test_blocks_when_device_is_ignored(self) -> None:
        """Given ignored SDK trust; When sending; Then a manual pin alone cannot authorize it."""
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().ignore_device(self.receiver_device())
        await self.assert_blocked()

    async def test_blocks_when_device_is_blacklisted(self) -> None:
        """Given blacklisted SDK trust; When sending; Then a manual pin cannot override it."""
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().blacklist_device(self.receiver_device())
        await self.assert_blocked()

    async def test_blocks_without_upload_when_whoami_has_a_different_device(self) -> None:
        """Given a token bound to another device; When sending; Then no keys are uploaded."""
        identity = self.server.identities[self.connection.access_token]
        self.server.identities[self.connection.access_token] = replace(identity, device_id="OTHER")
        await self.assert_blocked()
        self.assertEqual([record.kind for record in self.server.records], ["whoami"])
