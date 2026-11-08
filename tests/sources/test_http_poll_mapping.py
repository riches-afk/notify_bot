from dataclasses import replace
from typing import TypedDict
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import ContentKind, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.http_poll_fixture import poll_source


class MappingOverrides(TypedDict, total=False):
    content_kind: ContentKind
    content_path: str
    external_id_path: str
    occurred_at_path: str
    items_path: str


class HttpPollMappingTests(IsolatedAsyncioTestCase):
    async def test_rejects_document_when_json_is_not_strict(self) -> None:
        """Given malformed or unsafe JSON; When decoding HTTPS; Then reject the whole page."""
        bodies = (
            b"{", b'[{"payload":NaN}]', b'[{"payload":Infinity}]', b'[{"payload":1e999}]',
            b'[{"payload":"\\ud800"}]', b'[{"\\ud800":1,"payload":0}]',
            b'[{"payload":"\xff"}]', b"[" * 1000 + b"0" + b"]" * 1000,
            b'[{"payload":' + b"[" * 65 + b"0" + b"]" * 65 + b"}]",
        )
        with https_server() as server:
            async with poll_source(server) as source:
                for body in bodies:
                    server.enqueue(HttpResponse(body=body))
                    with self.subTest(body=body[:30]), self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertEqual(raised.exception.code, "decode")

    async def test_rejects_page_when_any_record_is_invalid(self) -> None:
        """Given invalid mapping shapes; When fetching; Then return no partial batch."""
        cases: tuple[tuple[bytes, MappingOverrides], ...] = (
            (b"{}", {}), (b"[null]", {}), (b"[{}]", {}),
            (b'[{"payload":1}]', {"content_kind": "text"}),
            (b'[{"payload":null}]', {"content_kind": "text"}),
            (b'[{"payload":0}]', {"external_id_path": "id"}),
            (b'[{"payload":0,"id":1}]', {"external_id_path": "id"}),
            (b'[{"payload":0,"id":true}]', {"external_id_path": "id"}),
            (b'[{"payload":0,"id":"  "}]', {"external_id_path": "id"}),
            (b'[{"payload":0,"at":null}]', {"occurred_at_path": "at"}),
            (b'[{"payload":0,"at":123}]', {"occurred_at_path": "at"}),
            (b'[{"payload":0,"at":"2026-01-01T00:00:00"}]', {"occurred_at_path": "at"}),
            (b'[{"payload":0}]', {"occurred_at_path": "at"}),
            (b'{"data":{"items":null}}', {"items_path": "data.items"}),
            (b'{"data":[]}', {"items_path": "data.items"}),
            (b'[{"data":[{"payload":0}]}]', {"content_path": "data.payload"}),
            (b'[{"payload":1},{}]', {}),
        )
        with https_server() as server:
            for body, changes in cases:
                settings = HttpExecutionSettings(server.url, "payload", "json")
                settings = replace(settings, **changes)
                server.enqueue(HttpResponse(body=body))
                with self.subTest(body=body, changes=changes):
                    async with poll_source(server, settings) as source:
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                    self.assertEqual(raised.exception.code, "mapping")

    async def test_accepts_nested_keys_when_paths_are_object_only(self) -> None:
        """Given nested objects; When mapping dotted paths; Then extract the requested fields."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=b'{"data":{"items":[{"nested":{"body":false}}]}}'))
            settings = HttpExecutionSettings(
                server.url, "nested.body", "json", items_path="data.items",
            )
            async with poll_source(server, settings) as source:
                batch = await source.fetch(None)
            self.assertEqual(batch.events[0].content.model_dump(), {"kind": "json", "value": False})

    async def test_enforces_count_when_page_reaches_batch_boundary(self) -> None:
        """Given configured and global boundaries; When mapping; Then accept only bounded pages."""
        with https_server() as server:
            for count, limit, accepted in ((100, 100, True), (101, 100, False), (3, 2, False)):
                body = b"[" + b','.join([b'{"payload":0}'] * count) + b"]"
                server.enqueue(HttpResponse(body=body))
                settings = HttpExecutionSettings(
                    server.url, "payload", "json", max_batch_events=limit,
                )
                async with poll_source(server, settings) as source:
                    with self.subTest(count=count, limit=limit):
                        if accepted:
                            self.assertEqual(len((await source.fetch(None)).events), count)
                        else:
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                            self.assertEqual(raised.exception.code, "limit")

    async def test_enforces_event_size_when_serialized_event_crosses_limit(self) -> None:
        """Given the exact serialized size; When applying a lower limit; Then reject only excess."""
        event_size = len(SourceEvent(content=TextContent(text="hello")).model_dump_json().encode())
        with https_server() as server:
            for limit, accepted in ((event_size, True), (event_size - 1, False), (262144, False)):
                body = b'[{"payload":"hello"}]' if limit < 262144 else (
                    b'[{"payload":"' + b"x" * 262144 + b'"}]'
                )
                server.enqueue(HttpResponse(body=body))
                settings = HttpExecutionSettings(
                    server.url, "payload", "text", max_event_bytes=limit,
                )
                async with poll_source(server, settings) as source:
                    with self.subTest(limit=limit):
                        if accepted:
                            self.assertEqual(
                                (await source.fetch(None)).events[0].content,
                                TextContent(text="hello"),
                            )
                        else:
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                            self.assertEqual(raised.exception.code, "limit")
