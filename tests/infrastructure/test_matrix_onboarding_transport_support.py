import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiohttp import web
from pydantic import JsonValue

from tests.sources.tls_fixture import tls_certificate


@dataclass(frozen=True, slots=True)
class OnboardingRequest:
    method: str
    path: str
    headers: dict[str, str] = field(repr=False)
    body: str = field(repr=False)


class OnboardingServer:
    def __init__(self, tls: ssl.SSLContext) -> None:
        self.tls = tls
        self.url = ""
        self.resolved_origin = ""
        self.redirect_to = ""
        self.payload: dict[str, JsonValue] | None = None
        self.requests: list[OnboardingRequest] = []
        self.status = 200
        self.disconnect = False
        self.hold = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(OnboardingRequest(
            request.method, request.path_qs, dict(request.headers), await request.text(),
        ))
        self.entered.set()
        if self.hold:
            await self.release.wait()
        if self.disconnect:
            assert request.transport is not None
            request.transport.abort()
            return web.Response(status=500)
        if self.status != 200:
            return web.json_response(
                {"errcode": "M_UNKNOWN", "error": "private-provider-error"}, status=self.status,
                headers={"Location": self.redirect_to or self.url + "/redirected"},
            )
        if self.payload is not None:
            return web.json_response(self.payload)
        if request.path == "/.well-known/matrix/client":
            return web.json_response({
                "m.homeserver": {"base_url": self.resolved_origin or self.url},
            })
        if request.path == "/_matrix/client/v3/login":
            if request.method == "GET":
                return web.json_response({"flows": [{"type": "m.login.password"}]})
            return web.json_response({"user_id": "@sender:fixture.invalid", "device_id": "NEW",
                                      "access_token": "private-returned-token"})
        if request.path == "/_matrix/client/v3/account/whoami":
            return web.json_response({"user_id": "@sender:fixture.invalid", "device_id": "NEW"})
        return web.json_response({})


@asynccontextmanager
async def onboarding_server() -> AsyncIterator[OnboardingServer]:
    temporary = partial(TemporaryDirectory, dir="runtime")
    with patch("tests.sources.tls_fixture.TemporaryDirectory", temporary), tls_certificate(
        prefix="matrix-onboard-", dns_names=("onboard-target.invalid",),
    ) as tls:
        server = OnboardingServer(tls.client_context)
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", server.handle)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls.server_context)
            await site.start()
            server.url = f"https://127.0.0.1:{runner.addresses[0][1]}"
            yield server
        finally:
            server.release.set()
            await runner.cleanup()
