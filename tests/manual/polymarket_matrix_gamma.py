import asyncio
from collections import Counter, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic
from typing import Final

from aiohttp import web

from tests.manual.polymarket_matrix_data import A, Digest
from tests.sources.tls_fixture import tls_certificate

QUERY: Final = (
    ("active", "true"), ("closed", "false"), ("archived", "false"),
    ("order", "volume24hr"), ("ascending", "false"), ("limit", "10"), ("offset", "0"),
)


class GammaFeed:
    def __init__(self, certificate: Path) -> None:
        self.certificate = certificate
        self.endpoint = ""
        self.phase = "initial"
        self.digest = A
        self.status = 200
        self.counts: Counter[str] = Counter()
        self.history: deque[tuple[str, int]] = deque(maxlen=64)
        self.errors = 0
        self.requests = 0
        self.first_at = 0.0
        self.first_entered = asyncio.Event()
        self.first_release = asyncio.Event()
        self.changed = asyncio.Condition()

    def publish(self, phase: str, digest: Digest, *, status: int = 200) -> None:
        assert len(self.counts) < 16, "gamma_phase_capacity"
        self.phase, self.digest, self.status = phase, digest, status

    async def wait_phase(self, phase: str, count: int = 2) -> None:
        async with asyncio.timeout(10), self.changed:
            await self.changed.wait_for(lambda: self.counts[phase] >= count)

    async def handle(self, request: web.Request) -> web.Response:
        self.requests += 1
        if (request.method != "GET" or request.path != "/events"
                or tuple(request.query.items()) != QUERY):
            self.errors += 1
            return web.Response(status=400)
        if not self.first_entered.is_set():
            self.first_at = monotonic()
            self.first_entered.set()
            async with asyncio.timeout(5):
                await self.first_release.wait()
        phase, digest, status = self.phase, self.digest, self.status
        async with self.changed:
            self.counts[phase] += 1
            self.history.append((phase, status))
            self.changed.notify_all()
        return web.json_response([item.wire() for item in digest.parents], status=status)


@asynccontextmanager
async def gamma_feed() -> AsyncIterator[GammaFeed]:
    with tls_certificate(prefix="polymarket-gamma-") as tls:
        feed = GammaFeed(tls.certificate_path)
        app = web.Application(client_max_size=4096)
        app.router.add_route("*", "/{path:.*}", feed.handle)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls.server_context)
            await site.start()
            feed.endpoint = f"https://127.0.0.1:{runner.addresses[0][1]}/events"
            yield feed
        finally:
            feed.first_release.set()
            await runner.cleanup()
