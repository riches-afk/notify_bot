import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.http_fixture import HttpResponse, HttpsServer


@dataclass(frozen=True, slots=True)
class CloseGateStream(httpx.AsyncByteStream):
    release: asyncio.Event
    fail: bool = False
    started: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"[]"

    async def aclose(self) -> None:
        self.started.set()
        await self.release.wait()
        self.finished.set()
        if self.fail:
            raise httpx.ReadError("private-close-value")


def event(identifier: str, title: str = "Parent event") -> dict[str, JsonValue]:
    return {"id": identifier, "title": title, "slug": "event-" + identifier, "volume24hr": 12.5}


def response(events: list[dict[str, JsonValue]]) -> HttpResponse:
    return HttpResponse(body=json.dumps(events, ensure_ascii=False).encode("utf-8"))


@asynccontextmanager
async def polymarket_source(
    server: HttpsServer, settings: PolymarketSettings | None = None,
) -> AsyncIterator[PolymarketTop10Source]:
    source = PolymarketTop10Source(
        settings or PolymarketSettings(), endpoint=server.url + "/events",
        client_factory=lambda: httpx.AsyncClient(
            verify=server.ssl_context, trust_env=False, follow_redirects=True,
        ),
    )
    try:
        yield source
    finally:
        await source.aclose()
