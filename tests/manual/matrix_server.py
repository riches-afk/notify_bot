import asyncio
import re
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import assert_never

from aiohttp import web
from pydantic import ValidationError

from tests.manual.matrix_events import MatrixEvents
from tests.manual.matrix_keys import MatrixKeys
from tests.manual.matrix_state import MatrixIdentity, MatrixState, RequestKind, WireRecord
from tests.manual.matrix_wire import matrix_error
from tests.sources.tls_fixture import tls_certificate


class MatrixServer(MatrixState):
    def __init__(self, client_ssl_context: ssl.SSLContext, limit: int) -> None:
        super().__init__(limit)
        self.client_ssl_context = client_ssl_context
        self.url = ""
        self.keys = MatrixKeys(self)
        self.events = MatrixEvents(self)

    async def handle(self, request: web.Request) -> web.Response:
        self.active_handlers += 1
        self.request_count += 1
        kind = self._kind(request)
        transaction = request.match_info.get("transaction")
        safe_transaction = transaction if transaction and re.fullmatch(
            r"[A-Za-z0-9_.-]{1,80}", transaction,
        ) else None
        self.records.append(WireRecord(kind, safe_transaction))
        fault = self.faults.get(kind)
        try:
            identity = self._identity(request)
            if identity is None:
                return matrix_error(401, "M_UNKNOWN_TOKEN")
            if kind in {"joined_members", "encryption", "room_send", "plaintext_room"}:
                if request.match_info["room"] != self.room_id:
                    return matrix_error(404, "M_NOT_FOUND")
                if self.members.get(identity.user_id) != "join":
                    return matrix_error(403, "M_FORBIDDEN")
            if fault is not None:
                fault.entered.set()
                if fault.hold:
                    async with asyncio.timeout(5):
                        await fault.release.wait()
                if fault.disconnect:
                    transport = request.transport
                    assert transport is not None
                    transport.abort()
                    return web.Response(status=500)
                if fault.status != 200:
                    code = "M_LIMIT_EXCEEDED" if fault.status == 429 else "M_UNKNOWN"
                    return matrix_error(fault.status, code)
            return await self._dispatch(request, identity, kind)
        except (ValidationError, ValueError):
            return matrix_error(400, "M_BAD_JSON")
        finally:
            self.active_handlers -= 1
            if fault is not None:
                fault.finished.set()

    def _identity(self, request: web.Request) -> MatrixIdentity | None:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        return self.identities.get(token or request.query.get("access_token", ""))

    @staticmethod
    def _kind(request: web.Request) -> RequestKind:
        name = request.match_info.route.name
        if name == "encryption_slash":
            return "encryption"
        if name == "room_send" and request.match_info["event_type"] != "m.room.encrypted":
            return "plaintext_room"
        if name == "to_device" and request.match_info["event_type"] != "m.room.encrypted":
            return "unknown"
        for kind in ("whoami", "sync", "joined_members", "encryption", "upload", "query", "claim",
                     "to_device", "room_send"):
            if name == kind:
                return kind
        return "unknown"

    async def _dispatch(
        self, request: web.Request, identity: MatrixIdentity, kind: RequestKind,
    ) -> web.Response:
        match kind:
            case "whoami":
                return web.json_response({"user_id": identity.user_id,
                                          "device_id": identity.device_id, "is_guest": False})
            case "sync":
                return self.events.sync(request, identity)
            case "joined_members":
                return self.events.joined_members()
            case "encryption":
                return self.events.encryption()
            case "upload":
                return await self.keys.upload(request, identity)
            case "query":
                return await self.keys.query(request)
            case "claim":
                return await self.keys.claim(request)
            case "to_device":
                return await self.events.to_device(request, identity)
            case "room_send":
                return await self.events.room_send(request, identity)
            case "plaintext_room":
                return matrix_error(400, "M_FORBIDDEN")
            case "unknown":
                return matrix_error(404, "M_UNRECOGNIZED")
            case unreachable:
                assert_never(unreachable)


@asynccontextmanager
async def matrix_server(*, limit: int = 100) -> AsyncIterator[MatrixServer]:
    """Serve only synthetic Matrix v3 traffic on ephemeral, verified loopback TLS."""
    with tls_certificate(prefix="relay-matrix-") as tls:
        server = MatrixServer(tls.client_context, limit)
        app = web.Application(client_max_size=262144)
        prefix = "/_matrix/client/v3"
        for method, path, name in (
            ("GET", "/account/whoami", "whoami"), ("GET", "/sync", "sync"),
            ("GET", "/rooms/{room}/joined_members", "joined_members"),
            ("GET", "/rooms/{room}/state/m.room.encryption", "encryption"),
            ("POST", "/keys/upload", "upload"), ("POST", "/keys/query", "query"),
            ("POST", "/keys/claim", "claim"),
            ("PUT", "/sendToDevice/{event_type}/{transaction}", "to_device"),
            ("PUT", "/rooms/{room}/send/{event_type}/{transaction}", "room_send"),
        ):
            app.router.add_route(method, prefix + path, server.handle, name=name)
        app.router.add_get(prefix + "/rooms/{room}/state/m.room.encryption/", server.handle,
                           name="encryption_slash")
        app.router.add_route("*", "/{unknown:.*}", server.handle)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls.server_context)
            await site.start()
            address = runner.addresses[0]
            server.url = f"https://127.0.0.1:{address[1]}"
            yield server
        finally:
            for fault in server.faults.values():
                fault.release.set()
            await runner.cleanup()
            server.closed = True
            server.device_keys.clear()
            server.one_time_keys.clear()
            server.timeline.clear()
            server.to_device.clear()
            server.transactions.clear()
