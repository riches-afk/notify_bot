from dataclasses import replace
from unittest.mock import patch

from aiohttp import web

from relay_engine.infrastructure.matrix_api import AsyncClientConfig
from relay_engine.infrastructure.matrix_query import (
    authenticate_connection,
    observe_devices,
    observe_own_device,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.infrastructure.matrix_session_wire_fixture import (
    MatrixSessionFixture,
    own_query_reply,
)
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixIdentity


class MatrixSessionIdentityTests(MatrixSessionFixture):
    async def test_refuses_upload_when_remote_own_device_has_foreign_keys(self) -> None:
        """Given a foreign registered identity; When sending; Then no overwrite is attempted."""
        identity = self.server.identities[self.connection.access_token]
        async with matrix_peer(self.server, identity, self.root / "foreign"):
            self.server.records.clear()
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_refuses_upload_when_own_query_omits_user_map(self) -> None:
        """Given ambiguous remote absence; When bootstrapping; Then no identity is published."""
        with own_query_reply(self.server, {"device_keys": {}, "failures": {}}):
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_refuses_upload_when_own_query_omits_failures(self) -> None:
        """Given an incomplete remote response; When bootstrapping; Then absence is unproven."""
        with own_query_reply(self.server, {"device_keys": {self.connection.user_id: {}}}):
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_refuses_upload_when_own_query_contains_failures(self) -> None:
        """Given a failed remote observation; When bootstrapping; Then no key upload follows."""
        with own_query_reply(self.server, {
            "device_keys": {self.connection.user_id: {}}, "failures": {"server": {}},
        }):
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_refuses_upload_when_own_query_contains_unrequested_users(self) -> None:
        """Given an extra response user; When bootstrapping; Then the response is rejected."""
        with own_query_reply(self.server, {
            "device_keys": {self.connection.user_id: {}, "@extra:fixture.invalid": {}},
            "failures": {},
        }):
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_refuses_upload_when_whoami_device_is_missing(self) -> None:
        """Given token-only user authentication; When sending; Then device binding is required."""
        async def dispatch(
            request: web.Request, identity: MatrixIdentity, kind: str,
        ) -> web.Response:
            return web.json_response({"user_id": self.connection.user_id})

        with patch.object(self.server, "_dispatch", dispatch):
            await self.assert_blocked()
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_observes_unknown_candidates_without_granting_trust(self) -> None:
        """Given a new signed device; When observing; Then manual authorization remains absent."""
        candidate = self.server.provision("receiver", "NEW")
        async with matrix_peer(self.server, candidate, self.root / "candidate"):
            with open_matrix_state(self.connection, self.path) as state:
                async with GuardedMatrixClient(MatrixTransportConfig(
                    self.connection, 3, self.server.client_ssl_context, str(self.path),
                    AsyncClientConfig(store=state.store_factory, store_name="crypto.db",
                                      pickle_key=self.connection.pickle_key),
                ), MatrixTransportPolicy(self.server.room_id)) as client:
                    client.restore_login(self.connection.user_id, self.connection.device_id,
                                         self.connection.access_token)
                    await authenticate_connection(client, self.connection)
                    self.assertFalse(await observe_own_device(client, state.identity))
                    observation = await observe_devices(client, (candidate.user_id,))
                    self.assertEqual(len(observation.devices), 2)
                    store = state.attach_store()
                    self.assertIsNone(store.read_pin(candidate.user_id, candidate.device_id))
                    self.assertNotIn(candidate.device_id, client.device_store[candidate.user_id])

    async def test_rejects_when_whoami_user_differs(self) -> None:
        """Given another authenticated user; When sending; Then configured identity is immutable."""
        identity = self.server.identities[self.connection.access_token]
        self.server.identities[self.connection.access_token] = replace(
            identity, user_id="@another:fixture.invalid",
        )
        await self.assert_blocked()
        self.assertEqual([record.kind for record in self.server.records], ["whoami"])
