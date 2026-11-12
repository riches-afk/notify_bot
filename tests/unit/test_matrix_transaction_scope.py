import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import ClientSession, ClientTimeout, TCPConnector

from tests.infrastructure.matrix_transport_fixture import encrypted_content, encrypted_keyshare
from tests.manual.matrix_nio import RoomMessageText, RoomSendResponse
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import MatrixServer, matrix_server
from tests.manual.matrix_state import MatrixIdentity


@asynccontextmanager
async def _transaction_scope_http(
    server: MatrixServer, identity: MatrixIdentity,
) -> AsyncIterator[ClientSession]:
    async with ClientSession(
        base_url=server.url, timeout=ClientTimeout(total=2), trust_env=False,
        connector=TCPConnector(ssl=server.client_ssl_context),
        headers={"Authorization": f"Bearer {identity.access_token}"},
    ) as client:
        yield client


class MatrixTransactionScopeTests(IsolatedAsyncioTestCase):
    async def test_accepts_distinct_events_when_same_user_devices_reuse_transaction(self) -> None:
        """Given two nio devices; When both send one transaction; Then both messages decrypt."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                first_id = server.provision("sender", "FIRST")
                second_id = server.provision("sender", "SECOND")
                async with (
                    matrix_peer(server, first_id, Path(directory) / "first") as first,
                    matrix_peer(server, second_id, Path(directory) / "second") as second,
                ):
                    for peer, other in ((first, second_id), (second, first_id)):
                        await peer.refresh()
                        peer.client.verify_device(
                            peer.client.device_store[other.user_id][other.device_id],
                        )

                    sent = [await peer.client.room_send(
                        server.room_id, "m.room.message",
                        {"msgtype": "m.text", "body": body}, tx_id="same-device-tx",
                    ) for peer, body in ((first, "first device"), (second, "second device"))]
                    response = await first.full_sync()

                    assert isinstance(sent[0], RoomSendResponse)
                    assert isinstance(sent[1], RoomSendResponse)
                    self.assertNotEqual(sent[0].event_id, sent[1].event_id)
                    self.assertEqual(server.timeline_count, 2)
                    messages = response.rooms.join[server.room_id].timeline.events
                    self.assertEqual(len(messages), 2)
                    for message, body in zip(
                        messages, ("first device", "second device"), strict=True,
                    ):
                        assert isinstance(message, RoomMessageText)
                        self.assertEqual(message.body, body)
                        self.assertTrue(message.decrypted)

    async def test_returns_original_event_when_device_retries_with_same_or_refreshed_token(
        self,
    ) -> None:
        """Given a committed send; When the same device retries; Then tokens do not change scope."""
        for refresh_token in (False, True):
            with self.subTest(refresh_token=refresh_token), TemporaryDirectory() as directory:
                async with asyncio.timeout(10), matrix_server() as server:
                    identity = server.provision("sender", "SENDER")
                    async with matrix_peer(server, identity, Path(directory)) as peer:
                        sent = await peer.client.room_send(
                            server.room_id, "m.room.message",
                            {"msgtype": "m.text", "body": "original"}, tx_id="retry-tx",
                        )
                        if refresh_token:
                            identity = replace(identity, access_token="fixture:refreshed")
                            server.identities[identity.access_token] = identity
                            peer.client.restore_login(
                                identity.user_id, identity.device_id, identity.access_token,
                            )

                        replay = await peer.client.room_send(
                            server.room_id, "m.room.message",
                            {"msgtype": "m.text", "body": "replacement"}, tx_id="retry-tx",
                        )

                        assert isinstance(sent, RoomSendResponse)
                        assert isinstance(replay, RoomSendResponse)
                        self.assertEqual(replay.event_id, sent.event_id)
                        self.assertEqual(server.timeline_count, 1)

    async def test_accepts_both_endpoints_when_room_and_keyshare_reuse_transaction(self) -> None:
        """Given native envelopes; When endpoint kinds reuse a transaction; Then neither aliases."""
        for device_first in (False, True):
            with self.subTest(device_first=device_first):
                async with asyncio.timeout(5), matrix_server() as server:
                    identity = server.provision("sender", "SENDER")
                    server.provision("peer", "PEER")
                    _, room_content = encrypted_content(server.room_id)
                    _, share_content = encrypted_keyshare()
                    requests = [
                        (f"/_matrix/client/v3/rooms/{server.room_id}"
                         "/send/m.room.encrypted/endpoint-tx", room_content),
                        ("/_matrix/client/v3/sendToDevice/m.room.encrypted/endpoint-tx",
                         share_content),
                    ]

                    async with _transaction_scope_http(server, identity) as client:
                        for path, content in reversed(requests) if device_first else requests:
                            async with client.put(path, json=content) as response:
                                self.assertEqual(response.status, 200)

                    self.assertEqual(server.timeline_count, 1)
                    self.assertEqual(len(server.to_device), 1)
                    self.assertEqual(len(server.transactions), 2)

    async def test_queues_once_when_device_retries_same_keyshare_endpoint(self) -> None:
        """Given one native Olm send; When retrying its endpoint/transaction; Then queue once."""
        async with asyncio.timeout(5), matrix_server() as server:
            identity = server.provision("sender", "SENDER")
            server.provision("peer", "PEER")
            _, content = encrypted_keyshare()
            path = "/_matrix/client/v3/sendToDevice/m.room.encrypted/share-retry"
            async with _transaction_scope_http(server, identity) as client:
                async with client.put(path, json=content) as response:
                    self.assertEqual(response.status, 200)

                async with client.put(path, json=content) as replay:
                    self.assertEqual(replay.status, 200)
                    self.assertEqual(await replay.json(), {})

            self.assertEqual(len(server.to_device), 1)
            self.assertEqual(len(server.transactions), 1)

    async def test_accepts_new_event_when_single_room_binding_changes_request_path(self) -> None:
        """Given one rebindable room; When its path changes; Then transactions stay separate."""
        async with asyncio.timeout(5), matrix_server() as server:
            identity = server.provision("sender", "SENDER")
            event_ids: list[str] = []
            async with _transaction_scope_http(server, identity) as client:

                for room_id in (server.room_id, "!rebound:fixture.invalid"):
                    server.room_id = room_id
                    _, content = encrypted_content(room_id)
                    async with client.put(
                        f"/_matrix/client/v3/rooms/{room_id}/send/m.room.encrypted/room-tx",
                        json=content,
                    ) as response:
                        self.assertEqual(response.status, 200)
                        event_ids.append((await response.json())["event_id"])

            self.assertEqual(len(set(event_ids)), 2)
            self.assertEqual(server.timeline_count, 2)

    async def test_rejects_new_transaction_when_drained_shares_reach_global_capacity(self) -> None:
        """Given two committed transactions; When queues drain; Then the transaction cap remains."""
        async with asyncio.timeout(5), matrix_server(limit=1) as server:
            identity = server.provision("sender", "SENDER")
            recipient = server.provision("peer", "PEER")
            _, room_content = encrypted_content(server.room_id)
            _, share_content = encrypted_keyshare()
            room_path = f"/_matrix/client/v3/rooms/{server.room_id}/send/m.room.encrypted/capped"
            device_path = "/_matrix/client/v3/sendToDevice/m.room.encrypted/capped"
            async with _transaction_scope_http(server, identity) as client:
                for path, content in ((room_path, room_content), (device_path, share_content)):
                    async with client.put(path, json=content) as response:
                        self.assertEqual(response.status, 200)
                async with _transaction_scope_http(server, recipient) as receiver:
                    async with receiver.get("/_matrix/client/v3/sync") as response:
                        since = (await response.json())["next_batch"]
                    async with receiver.get(
                        "/_matrix/client/v3/sync", params={"since": since},
                    ) as response:
                        self.assertEqual(response.status, 200)
                self.assertEqual(len(server.to_device), 0)

                async with client.put(device_path + "-new", json=share_content) as response:
                    self.assertEqual(response.status, 507)
                for path, content in ((room_path, room_content), (device_path, share_content)):
                    async with client.put(path, json=content) as replay:
                        self.assertEqual(replay.status, 200)

            self.assertEqual(len(server.transactions), server.limit * 2)
