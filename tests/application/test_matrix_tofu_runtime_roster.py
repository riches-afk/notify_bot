from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, initialize_room_tofu
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_session_fixture import message
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture, query_reply
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_wire import KeyQuery


class MatrixTofuRuntimeRosterTests(MatrixSessionFixture):
    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory(prefix="matrix-tofu-roster-")
        self.addCleanup(directory.cleanup)
        with patch("tempfile.tempdir", directory.name):
            await super().asyncSetUp()
        self.empty_user = "@empty:fixture.invalid"
        self.server.members[self.empty_user] = "join"

    def new_session(self) -> NioMatrixSession:
        return NioMatrixSession(self.options, self.connection,
                                ssl_context=self.server.client_ssl_context,
                                required_room=self.server.room_id)

    def freeze(self) -> None:
        keys = self.receiver.identity_keys
        baseline = RoomTofuBaseline(self.server.room_id, tuple(sorted(self.server.members)), (
            VerifiedMatrixDevice(self.receiver_id.user_id, self.receiver_id.device_id,
                                 keys["ed25519"], keys["curve25519"]),
        ))
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            migrate_room_tofu(store)
            initialize_room_tofu(store, baseline)

    async def blocked(self) -> None:
        with self.assertRaises(MatrixSessionError) as raised:
            await self.send()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertFalse(any(record.kind in {"to_device", "room_send"}
                             for record in self.server.records))

    async def test_sends_when_initial_member_still_has_an_explicit_empty_device_map(self) -> None:
        """Given a frozen roster; When a member still has no devices; Then allow unchanged trust."""
        self.freeze()

        await self.send()

        self.assertEqual(self.server.timeline_count, 1)

    async def test_blocks_when_an_initial_device_less_member_leaves(self) -> None:
        """Given an empty member in the baseline; When it leaves; Then compare the full user set."""
        self.freeze()
        self.server.members[self.empty_user] = "leave"

        await self.blocked()

    async def test_blocks_when_an_initial_empty_member_gains_an_already_pinned_device(self) -> None:
        """Given an empty member; When it gains a pinned device; Then reject new coverage."""
        self.freeze()
        identity = self.server.provision("empty", "NEW")
        async with matrix_peer(self.server, identity, self.root / "empty") as peer:
            keys = peer.identity_keys
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().pin_device(OlmDevice(identity.user_id, identity.device_id, keys))
        self.server.records.clear()

        await self.blocked()

    async def test_blocks_when_query_omits_the_initial_empty_member(self) -> None:
        """Given a frozen empty member; When its query entry is absent; Then reject partial data."""
        self.freeze()
        original = self.server.keys.query

        async def query(request: web.Request) -> web.Response:
            payload = KeyQuery.model_validate_json(await request.read())
            if self.empty_user not in payload.device_keys:
                return await original(request)
            return web.json_response({"device_keys": {
                user: {device: keys.model_dump(mode="json")
                       for (owner, device), keys in self.server.device_keys.items()
                       if owner == user}
                for user in self.server.members if user != self.empty_user
            }, "failures": {}})

        with patch.object(self.server.keys, "query", query):
            await self.blocked()

    async def test_blocks_when_a_full_roster_query_reports_failures(self) -> None:
        """Given an existing baseline; When upstream query fails; Then no partial trust is used."""
        self.freeze()
        with query_reply(self.server, {"device_keys": {}, "failures": {"remote": {}}}):
            await self.blocked()

    async def test_blocks_when_fresh_signed_device_data_changes(self) -> None:
        """Given TOFU with an empty member; When signed fields change; Then reject signatures."""
        self.freeze()
        pair = (self.receiver_id.user_id, self.receiver_id.device_id)
        keys = self.server.device_keys[pair]
        self.server.device_keys[pair] = keys.model_copy(update={"algorithms": []})

        await self.blocked()

    async def test_keeps_manual_nonempty_policy_when_room_has_no_baseline(self) -> None:
        """Given a manual room with an empty member; When sending; Then keep strict policy."""
        session = NioMatrixSession(self.options, self.connection,
                                   ssl_context=self.server.client_ssl_context)
        self.addAsyncCleanup(session.aclose)

        with self.assertRaises(MatrixSessionError) as raised:
            await session.send_encrypted(message(self.server))

        self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(self.server.timeline_count, 0)

    async def test_rejects_before_peer_io_when_session_requires_a_different_room(self) -> None:
        # Given
        self.server.members[self.empty_user] = "leave"
        session = NioMatrixSession(self.options, self.connection,
                                   ssl_context=self.server.client_ssl_context,
                                   required_room="!other:fixture.invalid")
        self.addAsyncCleanup(session.aclose)
        requests = self.server.request_count

        # When / Then
        with self.assertRaises(MatrixSessionError) as raised:
            await session.send_encrypted(message(self.server))

        self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(self.server.request_count, requests)
        self.assertEqual(self.server.timeline_count, 0)
        self.assertEqual(self.receiver.room_key_count, 0)

    async def test_blocks_when_required_baseline_row_is_missing_in_v2_store(self) -> None:
        """Given migrated schema without its row; When sending; Then never initialize trust."""
        with open_matrix_state(self.connection, self.path) as state:
            migrate_room_tofu(state.attach_store())

        await self.blocked()

    async def test_blocks_when_required_baseline_data_is_malformed(self) -> None:
        """Given a synthetic malformed row; When sending; Then fail permanently before sharing."""
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            migrate_room_tofu(store)
            store.database.connection().execute(
                "INSERT INTO relay_matrix_room_tofu VALUES(?,1,?,?)",
                (self.server.room_id, "{}", "[]"),
            )

        await self.blocked()
