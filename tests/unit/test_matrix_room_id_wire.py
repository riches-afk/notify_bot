import asyncio
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from urllib.parse import urlsplit

from relay_engine.domain.matrix import MatrixMessage, require_room_id
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import Api
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy
from tests.infrastructure.matrix_transport_fixture import encrypted_content, guarded_client
from tests.manual.matrix_nio import RoomMessageText, RoomSendResponse, ShareGroupSessionResponse
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server


class MatrixRoomIdApiTests(TestCase):
    def test_quotes_room_as_one_segment_when_sdk_builds_send_and_state_paths(self) -> None:
        """Given supported IDs; When calling the real SDK API; Then preserve one encoded segment."""
        rooms = (
            ("!room:example.invalid", "%21room%3Aexample.invalid"),
            ("!opaque:[::1]:8448", "%21opaque%3A%5B%3A%3A1%5D%3A8448"),
            ("!a+&=b:example.invalid", "%21a%2B%26%3Db%3Aexample.invalid"),
            ("!e\u0301:example.invalid", "%21e%CC%81%3Aexample.invalid"),
            ("!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ",
             "%21Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ"),
            ("!__________________________________________8",
             "%21__________________________________________8"),
        )
        for room, encoded in rooms:
            with self.subTest(room=room):
                room = require_room_id(room)
                policy = MatrixTransportPolicy(room)

                method, path, _ = Api.room_send("", room, "m.room.encrypted", {}, "stable-tx")
                state_method, state_path = Api.room_get_state_event("", room, "m.room.encryption")

                self.assertEqual(method, "PUT")
                self.assertEqual(urlsplit(path).path,
                                 f"/_matrix/client/v3/rooms/{encoded}/send/m.room.encrypted/stable-tx")
                self.assertEqual(urlsplit(state_path).path,
                                 f"/_matrix/client/v3/rooms/{encoded}/state/m.room.encryption")
                self.assertFalse(policy.check(state_method, state_path, None))


class MatrixRoomIdCryptoTests(IsolatedAsyncioTestCase):
    async def test_decrypts_message_when_real_peers_share_a_colonless_room(self) -> None:
        """Given independent nio stores; When sending in a v12-shaped room; Then Megolm decrypts."""
        message = MatrixMessage(
            "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ",
            "colonless room \u96ea", "colonless-tx",
        )
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                server.room_id = message.room_id
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with (
                    matrix_peer(server, sender_id, Path(directory) / "sender") as sender,
                    matrix_peer(server, receiver_id, Path(directory) / "receiver") as receiver,
                ):
                    await sender.refresh()
                    device = sender.client.device_store[receiver_id.user_id][receiver_id.device_id]
                    self.assertTrue(sender.client.verify_device(device))
                    shared = await sender.client.share_group_session(message.room_id)
                    assert isinstance(shared, ShareGroupSessionResponse)
                    self.assertEqual(shared.users_shared_with,
                                     {(receiver_id.user_id, receiver_id.device_id)})
                    await receiver.full_sync()
                    self.assertEqual(receiver.room_key_count, 1)

                    sent = await sender.client.room_send(
                        message.room_id, "m.room.message",
                        {"msgtype": "m.text", "body": message.body}, tx_id=message.transaction_id,
                    )
                    received = await receiver.full_sync()

                    self.assertIsInstance(sent, RoomSendResponse)
                    events = received.rooms.join[message.room_id].timeline.events
                    self.assertEqual(len(events), 1)
                    event = events[0]
                    assert isinstance(event, RoomMessageText)
                    self.assertEqual(event.body, message.body)
                    self.assertTrue(event.decrypted)
                    kinds = [record.kind for record in server.records]
                    self.assertLess(kinds.index("to_device"), kinds.index("room_send"))
                    self.assertNotIn("plaintext_room", kinds)
                    self.assertNotIn(message.body, repr(server.timeline))
                    self.assertTrue(server.client_ssl_context.check_hostname)
                    self.assertEqual(server.client_ssl_context.verify_mode, ssl.CERT_REQUIRED)

    async def test_sends_ciphertext_when_guard_permit_matches_a_colonless_room(self) -> None:
        """Given native Megolm and a room permit; When using nio's path; Then admit one send."""
        async with asyncio.timeout(5), matrix_server() as server:
            server.room_id = "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ"
            async with guarded_client(server) as client:
                permit, content = encrypted_content(server.room_id)
                request = Api.room_send("", server.room_id, "m.room.encrypted", content,
                                        permit.transaction_id)

                with client.policy.attempt():
                    client.policy.arm_room(permit)
                    response = await client.send(*request)

                    self.assertEqual(response.status, 200)
                    with self.assertRaises(MatrixSessionError):
                        await client.send(*request)
                self.assertEqual(server.request_count, 1)
                self.assertEqual(server.timeline_count, 1)
                self.assertEqual(server.records[-1].kind, "room_send")

    async def test_denies_egress_when_colonless_room_path_is_rewritten(self) -> None:
        """Given a bound room permit; When room encoding or identity differs; Then emit no HTTP."""
        async with asyncio.timeout(5), matrix_server() as server:
            server.room_id = "!Nhcu5BS-UMnFX7hBVfVSoXiD7OgH6iRT-xyIuqDnpYQ"
            async with guarded_client(server) as client:
                permit, content = encrypted_content(server.room_id)
                method, path, body = Api.room_send("", server.room_id, "m.room.encrypted", content,
                                                 permit.transaction_id)
                paths = (path.replace("%21", "!"), path.replace("%21", "%2521"),
                         path.replace("Nhcu", "Xhcu"))

                for candidate in paths:
                    with self.subTest(path=candidate), client.policy.attempt():
                        client.policy.arm_room(permit)
                        with self.assertRaises(MatrixSessionError):
                            await client.send(method, candidate, body)

                self.assertEqual(server.request_count, 0)
