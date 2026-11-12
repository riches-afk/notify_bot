import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import ClientConnectorCertificateError, ClientSession, ClientTimeout

from tests.manual.matrix_nio import (
    ErrorResponse,
    OlmUnverifiedDeviceError,
    RoomMessageText,
    RoomSendResponse,
    ShareGroupSessionResponse,
)
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server


class MatrixControlTests(IsolatedAsyncioTestCase):
    async def test_exposes_exact_state_routes_when_room_gates_change(self) -> None:
        """Given room gates; When reading exact state/member routes; Then expose current state."""
        async with asyncio.timeout(5), matrix_server() as server:
            identity = server.provision("sender", "SENDER")
            other = server.provision("receiver", "RECEIVER")
            server.members[other.user_id] = "leave"
            async with ClientSession(timeout=ClientTimeout(total=2)) as client:
                prefix = f"{server.url}/_matrix/client/v3/rooms/{server.room_id}"
                headers = {"Authorization": f"Bearer {identity.access_token}"}
                for suffix in ("", "/"):
                    async with client.get(
                        prefix + "/state/m.room.encryption" + suffix,
                        headers=headers, ssl=server.client_ssl_context,
                    ) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(await response.json(),
                                         {"algorithm": "m.megolm.v1.aes-sha2"})
                async with client.get(
                    prefix + "/joined_members", headers=headers, ssl=server.client_ssl_context,
                ) as response:
                    self.assertEqual(await response.json(), {"joined": {
                        identity.user_id: {"display_name": None, "avatar_url": None},
                    }})
                server.encrypted = False
                async with client.get(
                    prefix + "/state/m.room.encryption/", headers=headers,
                    ssl=server.client_ssl_context,
                ) as response:
                    self.assertEqual(response.status, 404)
                async with client.get(
                    prefix + "/state/m.room.encryption/extra", headers=headers,
                    ssl=server.client_ssl_context,
                ) as response:
                    self.assertEqual(response.status, 404)

    async def test_shares_with_ignored_device_when_a_new_device_is_verified(self) -> None:
        """Given a new device; When verifying it alongside an ignored peer; Then both decrypt."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with (
                    matrix_peer(server, sender_id, Path(directory) / "sender") as sender,
                    matrix_peer(server, receiver_id, Path(directory) / "receiver") as receiver,
                ):
                    await sender.refresh()
                    original = sender.client.device_store[receiver_id.user_id][
                        receiver_id.device_id
                    ]
                    sender.client.ignore_device(original)
                    extra_id = server.provision("receiver", "EXTRA")
                    async with matrix_peer(server, extra_id, Path(directory) / "extra") as extra:
                        await sender.refresh()
                        device = sender.client.device_store[extra_id.user_id][extra_id.device_id]
                        self.assertFalse(device.verified)
                        with self.assertRaises(OlmUnverifiedDeviceError):
                            await sender.client.share_group_session(server.room_id)
                        sender.client.verify_device(device)

                        share = await sender.client.share_group_session(server.room_id)
                        await receiver.full_sync()
                        await extra.full_sync()
                        await sender.client.room_send(
                            server.room_id, "m.room.message",
                            {"msgtype": "m.text", "body": "two devices"}, tx_id="multi-device",
                        )

                        assert isinstance(share, ShareGroupSessionResponse)
                        self.assertEqual(share.users_shared_with, {
                            (receiver_id.user_id, receiver_id.device_id),
                            (extra_id.user_id, extra_id.device_id),
                        })
                        self.assertTrue(original.ignored)
                        self.assertFalse(original.verified)
                        for peer in (receiver, extra):
                            response = await peer.full_sync()
                            event = response.rooms.join[server.room_id].timeline.events[0]
                            assert isinstance(event, RoomMessageText)
                            self.assertEqual(event.body, "two devices")
                            self.assertTrue(event.decrypted)

    async def test_requeries_genuine_changed_keys_when_device_uses_a_fresh_store(self) -> None:
        """Given a pinned device; When a fresh store uploads new keys; Then detect change."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with matrix_peer(server, sender_id, Path(directory) / "sender") as sender:
                    async with matrix_peer(
                        server, receiver_id, Path(directory) / "original",
                    ) as original:
                        old_keys = original.identity_keys
                        await sender.refresh()
                    async with matrix_peer(
                        server, receiver_id, Path(directory) / "replacement",
                    ) as replacement:

                        await sender.refresh()

                        self.assertNotEqual(old_keys, replacement.identity_keys)
                        device = sender.client.device_store[receiver_id.user_id][
                            receiver_id.device_id
                        ]
                        self.assertEqual(device.ed25519, old_keys["ed25519"])
                        uploaded = server.device_keys[(receiver_id.user_id, receiver_id.device_id)]
                        self.assertEqual(uploaded.keys[f"ed25519:{receiver_id.device_id}"],
                                         replacement.identity_keys["ed25519"])

    async def test_rejects_new_messages_when_ciphertext_capacity_is_exhausted(self) -> None:
        """Given two ciphertext slots; When sending three Megolm events; Then reject overflow."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(10), matrix_server(limit=2) as server:
                identity = server.provision("sender", "SENDER")
                async with matrix_peer(server, identity, Path(directory)) as peer:
                    results = [await peer.client.room_send(
                        server.room_id, "m.room.message",
                        {"msgtype": "m.text", "body": "bounded"}, tx_id=f"bounded-{index}",
                    ) for index in range(3)]

                    self.assertIsInstance(results[0], RoomSendResponse)
                    self.assertIsInstance(results[1], RoomSendResponse)
                    assert isinstance(results[2], ErrorResponse)
                    self.assertEqual(results[2].status_code, "M_RESOURCE_LIMIT_EXCEEDED")
                    self.assertEqual(server.timeline_count, 2)
                    self.assertEqual(len(server.records), 2)
                    self.assertLessEqual(len(server.transactions), 4)

    async def test_rejects_certificate_when_private_ca_is_not_trusted(self) -> None:
        """Given private TLS; When using system roots; Then certificate verification fails."""
        async with (
            asyncio.timeout(5), matrix_server() as server,
            ClientSession(timeout=ClientTimeout(total=2)) as client,
        ):

            with self.assertRaises(ClientConnectorCertificateError):
                await client.get(f"{server.url}/_matrix/client/v3/account/whoami")

            self.assertEqual(server.request_count, 0)

    async def test_rejects_malformed_ciphertext_when_request_is_authenticated(self) -> None:
        """Given a user; When an encrypted route receives plaintext; Then retain nothing."""
        async with asyncio.timeout(5), matrix_server() as server:
            identity = server.provision("sender", "SENDER")
            async with ClientSession(timeout=ClientTimeout(total=2)) as client:
                async with client.put(
                    f"{server.url}/_matrix/client/v3/rooms/{server.room_id}"
                    "/send/m.room.encrypted/malformed",
                    json={"body": "not encrypted"}, ssl=server.client_ssl_context,
                    headers={"Authorization": f"Bearer {identity.access_token}"},
                ) as response:

                    self.assertEqual(response.status, 400)

                self.assertEqual(server.timeline_count, 0)
                self.assertNotIn("not encrypted", repr(server.records))

    async def test_distinguishes_credentials_when_identifier_delimiters_overlap(self) -> None:
        """Given delimiter-like identifiers; When provisioning; Then identities remain distinct."""
        async with matrix_server() as server:

            first = server.provision("a-b", "c")
            second = server.provision("a", "b-c")

            self.assertNotEqual(first.user_id, second.user_id)
            self.assertNotEqual(first.access_token, second.access_token)

    async def test_marks_missing_device_when_key_query_gate_hides_it(self) -> None:
        """Given a known device; When query hides it; Then nio marks it deleted."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(10), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with (
                    matrix_peer(server, sender_id, Path(directory) / "sender") as sender,
                    matrix_peer(server, receiver_id, Path(directory) / "receiver"),
                ):
                    await sender.refresh()
                    server.hidden_devices.add((receiver_id.user_id, receiver_id.device_id))

                    await sender.refresh()

                    device = sender.client.device_store[receiver_id.user_id][receiver_id.device_id]
                    self.assertTrue(device.deleted)

    async def test_closes_store_when_peer_context_exits(self) -> None:
        """Given a real peer; When its context exits; Then its SQLite connection is closed."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(5), matrix_server() as server:
                identity = server.provision("receiver", "RECEIVER")

                async with matrix_peer(server, identity, Path(directory)) as receiver:
                    store = receiver.client.store
                    assert store is not None

                self.assertTrue(store.database.is_closed())
