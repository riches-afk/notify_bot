import asyncio
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import ClientConnectionError, ClientSession, ClientTimeout

from tests.manual.matrix_nio import (
    ErrorResponse,
    RoomMessageText,
    RoomSendResponse,
    ShareGroupSessionResponse,
)
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server
from tests.manual.matrix_state import MatrixFault


class MatrixCryptoTests(IsolatedAsyncioTestCase):
    async def test_decrypts_megolm_when_real_peers_exchange_signed_keys(self) -> None:
        """Given independent stores; When sharing over Olm; Then only encrypted sends decrypt."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with (
                    matrix_peer(server, sender_id, Path(directory) / "sender") as sender,
                    matrix_peer(server, receiver_id, Path(directory) / "receiver") as receiver,
                ):
                    await sender.refresh()
                    device = sender.client.device_store[receiver_id.user_id][receiver_id.device_id]
                    self.assertTrue(sender.client.verify_device(device))
                    share = await sender.client.share_group_session(server.room_id)
                    self.assertIsInstance(share, ShareGroupSessionResponse)
                    assert isinstance(share, ShareGroupSessionResponse)
                    self.assertEqual(share.users_shared_with,
                                     {(receiver_id.user_id, receiver_id.device_id)})
                    await receiver.full_sync()
                    self.assertEqual(receiver.room_key_count, 1)

                    sent = await sender.client.room_send(
                        server.room_id, "m.room.message",
                        {"msgtype": "m.text", "body": "independent decrypt"}, tx_id="stabletx",
                    )
                    replay = await sender.client.room_send(
                        server.room_id, "m.room.message",
                        {"msgtype": "m.text", "body": "must not replace"}, tx_id="stabletx",
                    )
                    response = await receiver.full_sync()

                    self.assertIsInstance(sent, RoomSendResponse)
                    assert isinstance(sent, RoomSendResponse)
                    assert isinstance(replay, RoomSendResponse)
                    self.assertEqual(sent.event_id, replay.event_id)
                    messages = response.rooms.join[server.room_id].timeline.events
                    self.assertEqual(len(messages), 1)
                    self.assertIsInstance(messages[0], RoomMessageText)
                    assert isinstance(messages[0], RoomMessageText)
                    self.assertEqual(messages[0].body, "independent decrypt")
                    self.assertTrue(messages[0].decrypted)
                    kinds = [record.kind for record in server.records]
                    self.assertLess(kinds.index("to_device"), kinds.index("room_send"))
                    self.assertNotIn("plaintext_room", kinds)
                    self.assertNotIn("independent decrypt", repr(server.records))

    async def test_preserves_inbound_keys_when_receiver_reopens_store(self) -> None:
        """Given a received Olm key; When reopening SQLite; Then new Megolm still decrypts."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                receiver_path = Path(directory) / "receiver"
                async with matrix_peer(server, sender_id, Path(directory) / "sender") as sender:
                    async with matrix_peer(server, receiver_id, receiver_path) as receiver:
                        await sender.refresh()
                        sender.client.verify_device(
                            sender.client.device_store[receiver_id.user_id][receiver_id.device_id],
                        )
                        await sender.client.share_group_session(server.room_id)
                        await receiver.full_sync()
                        identity_keys = receiver.identity_keys
                    async with matrix_peer(server, receiver_id, receiver_path) as reopened:
                        self.assertEqual(reopened.identity_keys, identity_keys)

                        await sender.client.room_send(
                            server.room_id, "m.room.message",
                            {"msgtype": "m.text", "body": "after reopen"}, tx_id="after-reopen",
                        )
                        response = await reopened.full_sync()

                        event = response.rooms.join[server.room_id].timeline.events[0]
                        self.assertIsInstance(event, RoomMessageText)
                        assert isinstance(event, RoomMessageText)
                        self.assertEqual(event.body, "after reopen")
                        self.assertTrue(event.decrypted)
                        self.assertEqual(reopened.room_key_count, 0)

    async def test_reports_missing_coverage_when_to_device_share_fails(self) -> None:
        """Given a failed share endpoint; When explicitly sharing; Then coverage is empty."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                sender_id = server.provision("sender", "SENDER")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with (
                    matrix_peer(server, sender_id, Path(directory) / "sender") as sender,
                    matrix_peer(server, receiver_id, Path(directory) / "receiver") as receiver,
                ):
                    await sender.refresh()
                    sender.client.verify_device(
                        sender.client.device_store[receiver_id.user_id][receiver_id.device_id],
                    )
                    server.faults["to_device"] = MatrixFault(status=500)

                    share = await sender.client.share_group_session(server.room_id)
                    await receiver.full_sync()

                    assert isinstance(share, ShareGroupSessionResponse)
                    self.assertEqual(share.users_shared_with, set())
                    self.assertEqual(receiver.room_key_count, 0)
                    self.assertFalse(any(r.kind == "room_send" for r in server.records))


class MatrixProtocolTests(IsolatedAsyncioTestCase):
    async def test_rejects_plaintext_and_unknown_routes_when_authenticated(self) -> None:
        """Given synthetic auth; When sending plaintext/unknown routes; Then reject safely."""
        async with asyncio.timeout(5), matrix_server() as server:
            identity = server.provision("sender", "SENDER")
            async with ClientSession(timeout=ClientTimeout(total=2)) as client:
                headers = {"Authorization": f"Bearer {identity.access_token}"}
                for route, status in (("send/m.room.message/tx", 400), ("missing", 404)):
                    async with client.put(
                        f"{server.url}/_matrix/client/v3/rooms/{server.room_id}/{route}",
                        json={"body": "never retain this"}, headers=headers,
                        ssl=server.client_ssl_context,
                    ) as response:
                        self.assertEqual(response.status, status)
                async with client.get(
                    f"{server.url}/_matrix/client/v3/account/whoami",
                    ssl=server.client_ssl_context,
                ) as response:
                    self.assertEqual(response.status, 401)
            self.assertNotIn("never retain this", repr(server.records))
            self.assertEqual(server.timeline_count, 0)

    async def test_applies_status_faults_when_sdk_retries_are_disabled(self) -> None:
        """Given 429/500 faults; When nio queries whoami; Then each yields one error."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(10), matrix_server() as server:
                identity = server.provision("sender", "SENDER")
                async with matrix_peer(server, identity, Path(directory)) as peer:
                    for status in (429, 500):
                        server.faults["whoami"] = MatrixFault(status=status)
                        count = server.request_count

                        response = await peer.client.whoami()

                        assert isinstance(response, ErrorResponse)
                        self.assertEqual(response.status_code,
                                         "M_LIMIT_EXCEEDED" if status == 429 else "M_UNKNOWN")
                        self.assertEqual(server.request_count, count + 1)

    async def test_bounds_full_sync_when_server_delays_response(self) -> None:
        """Given a gated sync; When the outer deadline expires; Then nio cannot hang."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(10), matrix_server() as server:
                identity = server.provision("sender", "SENDER")
                async with matrix_peer(server, identity, Path(directory)) as peer:
                    fault = MatrixFault(hold=True)
                    server.faults["sync"] = fault

                    with self.assertRaises(TimeoutError):
                        await peer.full_sync(deadline=0.05)

                    self.assertTrue(fault.entered.is_set())
                    fault.release.set()
                    await fault.finished.wait()

    async def test_drains_handlers_when_exiting_with_a_held_request(self) -> None:
        """Given a held request; When exiting the server; Then release and drain handlers."""
        async with asyncio.timeout(5):
            before = asyncio.all_tasks()
            async with ClientSession(timeout=ClientTimeout(total=2)) as client:
                async with matrix_server() as server:
                    identity = server.provision("sender", "SENDER")
                    fault = MatrixFault(hold=True)
                    server.faults["whoami"] = fault
                    task = asyncio.create_task(client.get(
                        f"{server.url}/_matrix/client/v3/account/whoami",
                        headers={"Authorization": f"Bearer {identity.access_token}"},
                        ssl=server.client_ssl_context,
                    ))
                    await fault.entered.wait()
                response = await task
                response.release()
                self.assertTrue(fault.finished.is_set())
                self.assertTrue(server.closed)
                self.assertEqual(server.active_handlers, 0)
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(server.client_ssl_context.verify_mode, ssl.CERT_REQUIRED)

    async def test_disconnects_when_targeted_transport_fault_is_enabled(self) -> None:
        """Given a disconnect fault; When nio calls whoami; Then fail without retries."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(10), matrix_server() as server:
                identity = server.provision("sender", "SENDER")
                async with matrix_peer(server, identity, Path(directory)) as peer:
                    server.faults["whoami"] = MatrixFault(disconnect=True)
                    count = server.request_count

                    with self.assertRaises(ClientConnectionError):
                        await peer.client.whoami()

                    self.assertIn(server.request_count - count, (1, 2))
