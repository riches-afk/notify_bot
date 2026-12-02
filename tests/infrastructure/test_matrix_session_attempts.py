from dataclasses import replace
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_errors import MatrixSessionError
from tests.infrastructure.matrix_session_fixture import message
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture, accepted_ack_loss
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_state import MatrixFault, MatrixIdentity
from tests.manual.matrix_wire import KeyQuery


class MatrixSessionAttemptTests(MatrixSessionFixture):
    async def test_uses_fresh_groups_and_share_transactions_when_room_retry_is_needed(self) -> None:
        """Given a failed room attempt; When retried; Then stable delivery IDs use fresh keys."""
        outgoing = replace(message(self.server),
                           formatted_body="<strong>private exact</strong> receiver payload")
        self.server.faults["room_send"] = MatrixFault(status=500)
        with self.assertRaises(MatrixSessionError) as raised:
            await self.session.send_encrypted(outgoing)
        self.assertEqual(raised.exception.category, "unknown")
        del self.server.faults["room_send"]
        await self.session.send_encrypted(outgoing)
        shares = [r.transaction for r in self.server.records if r.kind == "to_device"]
        rooms = [r.transaction for r in self.server.records if r.kind == "room_send"]
        self.assertEqual(len(set(shares)), 2)
        self.assertEqual(rooms, ["stable-delivery", "stable-delivery"])
        response = await self.receiver.full_sync()
        event = response.rooms.join[self.server.room_id].timeline.events[0]
        self.assertIsInstance(event, RoomMessageText)
        assert isinstance(event, RoomMessageText)
        self.assertEqual(event.body, message(self.server).body)
        self.assertEqual(event.format, "org.matrix.custom.html")
        self.assertEqual(event.formatted_body, outgoing.formatted_body)

    async def test_deduplicates_when_server_accepted_before_ack_loss(self) -> None:
        """Given uncertain accepted ciphertext; When delivery retries; Then one event decrypts."""
        outgoing = replace(message(self.server),
                           formatted_body="<strong>private exact</strong> receiver payload")
        with accepted_ack_loss(self.server), self.assertRaises(MatrixSessionError) as raised:
            await self.session.send_encrypted(outgoing)
        self.assertEqual(raised.exception.category, "unknown")
        await self.session.send_encrypted(outgoing)
        self.assertEqual(self.server.timeline_count, 1)
        self.assertEqual(len({r.transaction for r in self.server.records
                              if r.kind == "to_device"}), 2)
        response = await self.receiver.full_sync()
        events = response.rooms.join[self.server.room_id].timeline.events
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], RoomMessageText)
        assert isinstance(events[0], RoomMessageText)
        self.assertEqual(events[0].body, message(self.server).body)
        self.assertEqual(events[0].format, "org.matrix.custom.html")
        self.assertEqual(events[0].formatted_body, outgoing.formatted_body)
        self.assertEqual([r.transaction for r in self.server.records if r.kind == "room_send"],
                         ["stable-delivery", "stable-delivery"])

    async def test_queries_each_attempt_with_its_fresh_sync_token(self) -> None:
        """Given serial sends; When preparing each; Then a fresh full roster query is mandatory."""
        original = self.server.keys.query
        tokens: list[tuple[str, str]] = []

        async def query(request: web.Request) -> web.Response:
            payload = KeyQuery.model_validate_json(await request.read())
            if payload.token is not None:
                tokens.append((payload.token, str(self.server.sequence)))
            return await original(request)

        with patch.object(self.server.keys, "query", query):
            await self.send("first")
            await self.send("second")
        self.assertEqual(len(tokens), 2)
        self.assertTrue(all(actual == expected for actual, expected in tokens))
        self.assertNotEqual(tokens[0][0], tokens[1][0])

    async def test_returns_rate_limit_without_retry_when_room_is_throttled(self) -> None:
        """Given a room 429; When sending; Then one durable attempt retains its typed category."""
        self.server.faults["room_send"] = MatrixFault(status=429)
        with self.assertRaises(MatrixSessionError) as raised:
            await self.send()
        self.assertEqual(raised.exception.category, "rate_limited")
        self.assertEqual(len([r for r in self.server.records if r.kind == "room_send"]), 1)

    async def test_retains_retry_hint_when_room_returns_rate_limit_json(self) -> None:
        """Given a Matrix retry hint; When throttled; Then expose it without hidden retries."""
        async def send(request: web.Request, identity: MatrixIdentity) -> web.Response:
            return web.json_response({"errcode": "M_LIMIT_EXCEEDED", "retry_after_ms": 1250},
                                     status=429)

        with (
            patch.object(self.server.events, "room_send", send),
            self.assertRaises(MatrixSessionError) as raised,
        ):
            await self.send()
        self.assertEqual(raised.exception.category, "rate_limited")
        self.assertEqual(raised.exception.retry_after_seconds, 1.25)
        self.assertEqual(len([r for r in self.server.records if r.kind == "room_send"]), 1)

    async def test_returns_unknown_when_success_ack_is_malformed(self) -> None:
        """Given possibly accepted ciphertext and a bad ACK; When sending; Then remain uncertain."""
        original = self.server.events.room_send

        async def send(request: web.Request, identity: MatrixIdentity) -> web.Response:
            await original(request, identity)
            return web.Response(text="not-json", content_type="application/json")

        with (
            patch.object(self.server.events, "room_send", send),
            self.assertRaises(MatrixSessionError) as raised,
        ):
            await self.send()
        self.assertEqual(raised.exception.category, "unknown")
        self.assertEqual(self.server.timeline_count, 1)

    async def test_keeps_pre_room_failures_known_when_key_query_disconnects(self) -> None:
        """Given a bootstrap disconnect; When sending; Then no room entry can be uncertain."""
        self.server.faults["query"] = MatrixFault(disconnect=True)
        with self.assertRaises(MatrixSessionError) as raised:
            await self.send()
        self.assertEqual(raised.exception.category, "transient")
        self.assertEqual(len([r for r in self.server.records if r.kind == "query"]), 1)
        self.assertEqual(self.server.timeline_count, 0)
