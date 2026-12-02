import asyncio
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.domain.models import TextContent, TextPresentation, TextSpan
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.clients.matrix_fixture import MatrixSecrets, request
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
                    self.assertEqual(event.source["content"], {
                        "msgtype": "m.text", "body": message(server).body,
                    })
                    self.assertIsNone(event.format)
                    self.assertIsNone(event.formatted_body)
                    self.assertTrue({"body", "msgtype", "format", "formatted_body"}.isdisjoint(
                        server.timeline[0].event.content,
                    ))
                    self.assertTrue(event.decrypted)
                    self.assertEqual(receiver.room_key_count, 1)
                    self.assertEqual(receipt.event_id, server.timeline[0].event.event_id)
                    self.assertNotIn("plaintext_room", [record.kind for record in server.records])

    async def test_decrypts_exact_rich_content_when_client_consumes_saved_presentation(
        self,
    ) -> None:
        """Given saved spans and native peers; When consumed; Then both bodies decrypt exactly."""
        presentation = TextPresentation(spans=(
            TextSpan(text="1. "),
            TextSpan(text='Title <tag> & "quote"', bold=True,
                     url='https://example.invalid/event?a=1&b="two"'),
            TextSpan(text="\nChance: "), TextSpan(text="62.5%", bold=True),
            TextSpan(text="\n**literal** <script>\n\n\u96ea"),
        ))
        plain = ('1. Title <tag> & "quote" (https://example.invalid/event?a=1&b="two")'
                 '\nChance: 62.5%\n**literal** <script>\n\n\u96ea')
        expected_html = (
            '1. <a href="https://example.invalid/event?a=1&amp;b=&quot;two&quot;">'
            '<strong>Title &lt;tag&gt; &amp; &quot;quote&quot;</strong></a>'
            '<br>Chance: <strong>62.5%</strong><br>**literal** &lt;script&gt;<br><br>\u96ea'
        )
        content = TextContent.model_validate_json(TextContent(
            text=plain, presentation=presentation,
        ).model_dump_json())
        with TemporaryDirectory() as directory:
            async with asyncio.timeout(15), matrix_server() as server:
                root = Path(directory)
                options, connection = sender_state(server, root / "sender")
                receiver_id = server.provision("receiver", "RECEIVER")
                async with matrix_peer(server, receiver_id, root / "receiver") as receiver:
                    pin_receiver(connection, root / "sender", receiver)
                    session = NioMatrixSession(options, connection,
                                               ssl_context=server.client_ssl_context)
                    secrets = MatrixSecrets()
                    secrets.values.update({
                        "MATRIX_HOMESERVER": connection.homeserver,
                        "MATRIX_USER_ID": connection.user_id,
                        "MATRIX_DEVICE_ID": connection.device_id,
                        "MATRIX_ACCESS_TOKEN": connection.access_token,
                        "MATRIX_PICKLE_KEY": connection.pickle_key,
                        "MATRIX_ROOM_ID": server.room_id,
                    })
                    client = MatrixClient(options, secrets, lambda _options, _connection: session)
                    try:
                        receipt = await client.send(request(content))
                        response = await receiver.full_sync()
                    finally:
                        await client.aclose()
                    event = response.rooms.join[server.room_id].timeline.events[0]
                    self.assertIsInstance(event, RoomMessageText)
                    assert isinstance(event, RoomMessageText)
                    self.assertEqual(event.body, plain)
                    self.assertEqual(event.format, "org.matrix.custom.html")
                    self.assertEqual(event.formatted_body, expected_html)
                    self.assertEqual(event.source["content"], {
                        "msgtype": "m.text", "body": plain, "format": "org.matrix.custom.html",
                        "formatted_body": expected_html,
                    })
                    self.assertTrue(event.decrypted)
                    self.assertEqual(receiver.room_key_count, 1)
                    wire = server.timeline[0].event
                    self.assertEqual(wire.type, "m.room.encrypted")
                    self.assertTrue({"body", "msgtype", "format", "formatted_body"}.isdisjoint(
                        wire.content,
                    ))
                    self.assertEqual(receipt.remote_message_id, wire.event_id)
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
