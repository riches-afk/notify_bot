import asyncio
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_session_fixture import message, pin_receiver, sender_state
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server


class MatrixEncryptedSendTests(IsolatedAsyncioTestCase):
    async def test_decrypts_exact_body_when_public_session_shares_over_olm(self) -> None:
        """Given independent native peers; When sending; Then the wire receiver decrypts exactly."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                root = Path(directory)
                options, connection = sender_state(server, root / "sender")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with matrix_peer(server, receiver_id, root / "receiver") as receiver:
                    pin_receiver(connection, root / "sender", receiver)
                    session = NioMatrixSession(options, connection,
                                               ssl_context=server.client_ssl_context)
                    try:
                        receipt = await session.send_encrypted(message(server))
                        response = await receiver.full_sync()
                    finally:
                        await session.aclose()
                    event = response.rooms.join[server.room_id].timeline.events[0]
                    self.assertIsInstance(event, RoomMessageText)
                    assert isinstance(event, RoomMessageText)
                    self.assertEqual(sha256(event.body.encode()).digest(),
                                     sha256(message(server).body.encode()).digest())
                    self.assertTrue(event.decrypted)
                    self.assertEqual(receiver.room_key_count, 1)
                    self.assertEqual(receipt.event_id, server.timeline[0].event.event_id)
                    self.assertNotIn("plaintext_room", [record.kind for record in server.records])

    async def test_retains_identity_and_pins_when_both_peers_restart(self) -> None:
        """Given a prior exchange; When both stores reopen; Then identities and trust survive."""
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(20), matrix_server() as server:
                root = Path(directory)
                options, connection = sender_state(server, root / "sender")
                receiver_id = server.provision("receiver", "RECEIVER")
                with open_matrix_state(connection, root / "sender") as state:
                    sender_identity = state.identity
                for index in range(2):
                    async with matrix_peer(server, receiver_id, root / "receiver") as receiver:
                        if index == 0:
                            pin_receiver(connection, root / "sender", receiver)
                            receiver_keys = receiver.identity_keys
                        else:
                            self.assertEqual(receiver.identity_keys, receiver_keys)
                        session = NioMatrixSession(options, connection,
                                                   ssl_context=server.client_ssl_context)
                        try:
                            await session.send_encrypted(message(server, f"delivery-{index}"))
                            response = await receiver.full_sync()
                        finally:
                            await session.aclose()
                        event = response.rooms.join[server.room_id].timeline.events[-1]
                        self.assertIsInstance(event, RoomMessageText)
                        assert isinstance(event, RoomMessageText)
                        self.assertEqual(event.body, message(server).body)
                with open_matrix_state(connection, root / "sender") as reopened:
                    self.assertEqual(reopened.identity, sender_identity)
