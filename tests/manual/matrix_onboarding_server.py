import asyncio
import re
import ssl
from collections import deque
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from typing import assert_never
from uuid import uuid4

from aiohttp import web
from pydantic import ValidationError

from tests.manual.matrix_onboarding_wire import (
    VERIFICATION_TYPES,
    OnboardingKind,
    OnboardingRecord,
    PasswordLogin,
    PublicKind,
    SyntheticAccount,
    VerificationRelay,
)
from tests.manual.matrix_server import MatrixServer
from tests.manual.matrix_state import MatrixFault, MatrixIdentity, RequestKind
from tests.manual.matrix_wire import matrix_error
from tests.sources.tls_fixture import TlsCertificate, tls_certificate


class MatrixOnboardingServer(MatrixServer):
    """Test-only additions; login/verification faults act after acceptance, before the ACK."""

    def __init__(self, client_ssl_context: ssl.SSLContext, limit: int) -> None:
        super().__init__(client_ssl_context, limit)
        self.discovery_origin: str | None = None
        self._accounts: dict[str, SyntheticAccount] = {}
        self.onboarding_records: deque[OnboardingRecord] = deque(maxlen=limit)
        self.onboarding_faults: dict[OnboardingKind, MatrixFault] = {}
        self.verification = VerificationRelay(self)
        self.verification_records = self.verification.records
        self.login_attempted = asyncio.Event()
        self.upload_entered = asyncio.Event()
        self.sync_entered = asyncio.Event()
        self.login_attempt_count = 0
        self.login_count = 0
        self.upload_count = 0
        self.sync_count = 0

    def account(
        self, localpart: str, *, mxid_server: MatrixServer | None = None,
    ) -> SyntheticAccount:
        """Map a synthetic account to this fixture or an explicit loopback discovery server."""
        self._identifier(localpart)
        origin = (mxid_server or self).url
        if re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}", origin) is None:
            raise AssertionError("Use an active loopback Matrix fixture")
        user = f"@{localpart}:{origin.removeprefix('https://')}"
        if user not in self._accounts:
            if len(self._accounts) >= 16:
                raise AssertionError("Synthetic account capacity exhausted")
            self._accounts[user] = SyntheticAccount(user, f"fixture-password:{localpart}")
        return self._accounts[user]

    def provision_device(self, account: SyntheticAccount, device_id: str) -> MatrixIdentity:
        self._identifier(device_id)
        if self._accounts.get(account.user_id) != account:
            raise AssertionError("Account must be provisioned by this fixture")
        if len(self.identities) >= 16 or self._device_exists(account.user_id, device_id):
            raise AssertionError("Synthetic device capacity or identity conflict")
        identity = MatrixIdentity(account.user_id, device_id, f"fixture-login:{uuid4().hex}")
        self.identities[identity.access_token] = identity
        self.members[identity.user_id] = "join"
        return identity

    def _device_exists(self, user_id: str, device_id: str) -> bool:
        return any((item.user_id, item.device_id) == (user_id, device_id)
                   for item in self.identities.values())

    @staticmethod
    def _identifier(value: str) -> None:
        if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value) is None:
            raise AssertionError("Use short synthetic Matrix identifiers")

    async def handle_onboarding(self, request: web.Request) -> web.Response:
        routes: dict[str, PublicKind] = {
            "discovery": "discovery", "login_info": "login_info", "login": "login",
        }
        kind = routes[request.match_info.route.name or ""]
        self.active_handlers += 1
        self.request_count += 1
        self.onboarding_records.append(OnboardingRecord(kind))
        try:
            match kind:
                case "discovery":
                    response = web.json_response({"m.homeserver": {
                        "base_url": self.discovery_origin or self.url,
                    }})
                case "login_info":
                    response = web.json_response({"flows": [{"type": "m.login.password"}]})
                case "login":
                    self.login_attempt_count += 1
                    self.login_attempted.set()
                    response = await self._login(request)
                case unreachable:
                    assert_never(unreachable)
            return await self._ack(request, response, kind)
        except (ValidationError, ValueError):
            return matrix_error(400, "M_BAD_JSON")
        finally:
            self.active_handlers -= 1

    async def _login(self, request: web.Request) -> web.Response:
        payload = PasswordLogin.model_validate_json(await request.read())
        account = self._accounts.get(payload.identifier.user)
        if account is None or payload.password != account.password:
            return matrix_error(403, "M_FORBIDDEN")
        device = payload.device_id
        if device is None:
            index = self.login_count + 1
            device = f"ONBOARD{index}"
            while self._device_exists(account.user_id, device):
                index += 1
                device = f"ONBOARD{index}"
        if self._device_exists(account.user_id, device):
            return matrix_error(403, "M_FORBIDDEN")
        if len(self.identities) >= 16:
            return matrix_error(507, "M_RESOURCE_LIMIT_EXCEEDED")
        identity = self.provision_device(account, device)
        self.login_count += 1
        return web.json_response({"user_id": identity.user_id, "device_id": identity.device_id,
                                  "access_token": identity.access_token})

    async def _ack(
        self, request: web.Request, response: web.Response, kind: OnboardingKind,
    ) -> web.Response:
        fault = self.onboarding_faults.get(kind)
        if fault is None:
            return response
        fault.entered.set()
        try:
            if fault.hold:
                async with asyncio.timeout(5):
                    await fault.release.wait()
            if fault.disconnect:
                assert request.transport is not None
                request.transport.abort()
                return web.Response(status=500)
            if fault.status != 200:
                return matrix_error(fault.status, "M_UNKNOWN")
            return response
        finally:
            fault.finished.set()

    @staticmethod
    def _kind(request: web.Request) -> RequestKind:
        if (request.match_info.route.name == "to_device"
                and request.match_info["event_type"] in VERIFICATION_TYPES):
            return "to_device"
        return MatrixServer._kind(request)

    async def _dispatch(
        self, request: web.Request, identity: MatrixIdentity, kind: RequestKind,
    ) -> web.Response:
        match kind:
            case "upload":
                self.upload_count += 1
                self.upload_entered.set()
            case "sync":
                self.sync_count += 1
                self.sync_entered.set()
            case "to_device" if request.match_info["event_type"] in VERIFICATION_TYPES:
                self.onboarding_records.append(OnboardingRecord("verification"))
                response = await self.verification.send(request, identity)
                return await self._ack(request, response, "verification")
            case ("whoami" | "joined_members" | "encryption" | "query" | "claim" | "to_device"
                  | "room_send" | "plaintext_room" | "unknown"):
                return await super()._dispatch(request, identity, kind)
            case unreachable:
                assert_never(unreachable)
        return await super()._dispatch(request, identity, kind)


@asynccontextmanager
async def matrix_onboarding_server(
    *, limit: int = 100, tls: TlsCertificate | None = None,
) -> AsyncIterator[MatrixOnboardingServer]:
    """Serve synthetic onboarding on ephemeral verified TLS; optionally share an owned test CA."""
    with ExitStack() as stack:
        certificate = tls or stack.enter_context(tls_certificate(prefix="relay-matrix-onboard-"))
        server = MatrixOnboardingServer(certificate.client_context, limit)
        app = web.Application(client_max_size=262144)
        for method, path, name in (
            ("GET", "/.well-known/matrix/client", "discovery"),
            ("GET", "/_matrix/client/v3/login", "login_info"),
            ("POST", "/_matrix/client/v3/login", "login"),
        ):
            app.router.add_route(method, path, server.handle_onboarding, name=name)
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
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=certificate.server_context)
            await site.start()
            server.url = f"https://127.0.0.1:{runner.addresses[0][1]}"
            yield server
        finally:
            for fault in (*server.faults.values(), *server.onboarding_faults.values()):
                fault.release.set()
            await runner.cleanup()
            server.closed = True
            server.device_keys.clear()
            server.one_time_keys.clear()
            server.timeline.clear()
            server.to_device.clear()
            server.transactions.clear()
            server.identities.clear()
            server._accounts.clear()
