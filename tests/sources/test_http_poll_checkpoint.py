import json
from unittest import IsolatedAsyncioTestCase
from urllib.parse import parse_qs

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.http_poll_fixture import poll_source


class HttpPollCheckpointTests(IsolatedAsyncioTestCase):
    async def test_advances_cursor_when_pages_repeat_the_same_records(self) -> None:
        """Given duplicate pages; When fetching each tick; Then preserve records and new cursors."""
        with https_server() as server:
            settings = HttpExecutionSettings(
                server.url, "payload", "json", items_path="items", cursor_query_param="cursor",
                next_checkpoint_path="next",
            )
            async with poll_source(server, settings) as source:
                server.enqueue(HttpResponse(body=b'{"items":[{"payload":0}],"next":1}'))
                server.enqueue(HttpResponse(body=b'{"items":[{"payload":0}],"next":2}'))
                first = await source.fetch(None)
                second = await source.fetch(first.checkpoint)
            self.assertEqual(first.events, second.events)
            self.assertEqual((first.checkpoint, second.checkpoint), (1, 2))
            self.assertEqual(server.records.qsize(), 2)

    async def test_advances_empty_page_when_checkpoint_is_scalar(self) -> None:
        """Given scalar cursors; When fetching and replaying; Then preserve type and query text."""
        checkpoints: tuple[JsonValue, ...] = (0, False, 2.5, "  opaque + / =  ")
        with https_server() as server:
            settings = HttpExecutionSettings(
                server.url, "payload", "json", items_path="items", cursor_query_param="cursor",
                next_checkpoint_path="next", query_params=(("category", "news"),),
            )
            async with poll_source(server, settings) as source:
                for checkpoint in checkpoints:
                    body = json.dumps({"items": [], "next": checkpoint}).encode()
                    server.enqueue(HttpResponse(body=body))
                    with self.subTest(checkpoint=checkpoint):
                        batch = await source.fetch(checkpoint)
                        self.assertEqual(batch.events, ())
                        self.assertTrue(batch.has_checkpoint)
                        self.assertIs(type(batch.checkpoint), type(checkpoint))
                        self.assertEqual(batch.checkpoint, checkpoint)
                        expected = (
                            checkpoint if isinstance(checkpoint, str) else json.dumps(checkpoint)
                        )
                        self.assertEqual(parse_qs(server.records.get_nowait().query), {
                            "category": ["news"], "cursor": [expected],
                        })

    async def test_keeps_checkpoint_when_next_value_is_null(self) -> None:
        """Given a null next value; When fetching; Then request no checkpoint update."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=b'{"items":[],"next":null}'))
            settings = HttpExecutionSettings(
                server.url, "payload", "json", items_path="items", cursor_query_param="cursor",
                next_checkpoint_path="next",
            )
            async with poll_source(server, settings) as source:
                batch = await source.fetch(None)
            self.assertFalse(batch.has_checkpoint)
            self.assertIsNone(batch.checkpoint)
            self.assertEqual(server.records.get_nowait().query, "")

    async def test_rejects_checkpoint_when_missing_or_container(self) -> None:
        """Given unusable next cursors; When fetching; Then reject rather than lose progress."""
        with https_server() as server:
            settings = HttpExecutionSettings(
                server.url, "payload", "json", items_path="items", cursor_query_param="cursor",
                next_checkpoint_path="next",
            )
            async with poll_source(server, settings) as source:
                for body in (b'{"items":[]}', b'{"items":[],"next":{}}', b'{"items":[],"next":[]}'):
                    server.enqueue(HttpResponse(body=body))
                    with self.subTest(body=body), self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertEqual(raised.exception.code, "checkpoint")

    async def test_ignores_input_checkpoint_when_cursor_is_not_configured(self) -> None:
        """Given no cursor mapping; When fetching with persisted data; Then never update it."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=b'[{"payload":null},{"payload":null}]'))
            async with poll_source(server) as source:
                batch = await source.fetch({"old": "checkpoint"})
            self.assertFalse(batch.has_checkpoint)
            self.assertEqual(len(batch.events), 2)
            self.assertEqual(server.records.get_nowait().query, "")

    async def test_rejects_input_when_cursor_is_not_a_finite_scalar(self) -> None:
        """Given invalid persisted cursors; When fetching; Then fail before the request."""
        with https_server() as server:
            settings = HttpExecutionSettings(
                server.url, "payload", "json", items_path="items", cursor_query_param="cursor",
                next_checkpoint_path="next",
            )
            async with poll_source(server, settings) as source:
                invalid: tuple[JsonValue, ...] = ({}, [], float("nan"), float("inf"))
                for checkpoint in invalid:
                    with (
                        self.subTest(checkpoint=checkpoint),
                        self.assertRaises(SourceError) as raised,
                    ):
                        await source.fetch(checkpoint)
                    self.assertEqual(raised.exception.code, "checkpoint")
            self.assertTrue(server.records.empty())
