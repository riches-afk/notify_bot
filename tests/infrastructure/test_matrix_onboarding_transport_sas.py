import asyncio
import json
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from pydantic import JsonValue

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import Api, ToDeviceMessage, ToDeviceResponse
from relay_engine.infrastructure.matrix_onboarding_policy import (
    MatrixOnboardingPolicy,
    MatrixSasScope,
)
from relay_engine.infrastructure.matrix_onboarding_transport import MatrixOnboardingClient
from relay_engine.infrastructure.matrix_transport import MatrixTransportConfig
from tests.infrastructure.test_matrix_onboarding_transport_support import (
    OnboardingServer,
    onboarding_server,
)
from tests.manual.matrix_state import ROOM_ID

SCOPE = MatrixSasScope("@peer:fixture.invalid", "PEER", "sas-transaction", "http-transaction")


def sas_client(server: OnboardingServer) -> MatrixOnboardingClient:
    connection = MatrixConnection(server.url, "@sender:fixture.invalid", "NEW", "private-token",
                                  "k" * 32)
    return MatrixOnboardingClient(MatrixTransportConfig(connection, ssl_context=server.tls),
                                  MatrixOnboardingPolicy(ROOM_ID))


def key_message(scope: MatrixSasScope = SCOPE) -> ToDeviceMessage:
    return ToDeviceMessage("m.key.verification.key", scope.peer_user_id, scope.peer_device_id,
                           {"transaction_id": scope.transaction_id, "key": "native-public-key"})


class MatrixOnboardingSasTests(IsolatedAsyncioTestCase):
    async def test_allows_passive_sas_when_recipient_and_transactions_are_scoped(self) -> None:
        """Given an exact scope; When SDK sends direct-start SAS messages; Then admit only SAS."""
        contents: dict[str, dict[str, JsonValue]] = {
            "m.key.verification.accept": {
                "transaction_id": SCOPE.transaction_id, "method": "m.sas.v1",
                "key_agreement_protocol": "curve25519-hkdf-sha256", "hash": "sha256",
                "message_authentication_code": "hkdf-hmac-sha256.v2",
                "short_authentication_string": ["emoji", "decimal"], "commitment": "native-hash",
            },
            "m.key.verification.key": {"transaction_id": SCOPE.transaction_id, "key": "native-key"},
            "m.key.verification.mac": {"transaction_id": SCOPE.transaction_id,
                                       "mac": {"ed25519:NEW": "native-mac"}, "keys": "native-keys"},
            "m.key.verification.cancel": {"transaction_id": SCOPE.transaction_id,
                                          "code": "m.user", "reason": "User canceled"},
        }
        async with onboarding_server() as server, sas_client(server) as client:
            for event_type, content in contents.items():
                message = ToDeviceMessage(event_type, SCOPE.peer_user_id, SCOPE.peer_device_id,
                                          content)
                with client.policy.sas(SCOPE):
                    response = await client.to_device(message, tx_id=SCOPE.request_id)
                self.assertIsInstance(response, ToDeviceResponse)
            self.assertEqual(len(server.requests), 4)
            for request in server.requests:
                self.assertEqual(request.headers.get("Authorization"), "Bearer private-token")
                self.assertNotIn("access_token", request.path)

    async def test_denies_sas_when_scope_is_absent_expired_or_owned_by_another_task(self) -> None:
        """Given scoped authority; When another task or a later send uses it; Then deny HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            with self.assertRaises(MatrixSessionError):
                await client.to_device(key_message(), tx_id=SCOPE.request_id)
            with client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError):
                await asyncio.create_task(client.to_device(key_message(), tx_id=SCOPE.request_id))
            with self.assertRaises(MatrixSessionError):
                await client.to_device(key_message(), tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_recipients_when_wildcards_or_unrelated_devices_are_used(self) -> None:
        """Given one exact peer/device; When recipient scope differs; Then emit no request."""
        async with onboarding_server() as server, sas_client(server) as client:
            for user, device in (("*", "PEER"), (SCOPE.peer_user_id, "*"),
                                 ("@other:fixture.invalid", "PEER"), (SCOPE.peer_user_id, "OTHER")):
                message = ToDeviceMessage("m.key.verification.key", user, device,
                                          {"transaction_id": SCOPE.transaction_id, "key": "public"})
                with client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError):
                    await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_aliases_when_sas_or_http_transaction_differs(self) -> None:
        """Given an exact scope; When content or path is aliased; Then deny before HTTP."""
        request = Api.to_device("", "m.key.verification.key", key_message().as_dict(),
                                SCOPE.request_id)
        method, path, body = request
        candidates = (
            (path, body.replace(SCOPE.transaction_id, "unrelated")),
            (path.replace(SCOPE.request_id, "unrelated"), body),
            (path.replace(SCOPE.request_id, "%68ttp-transaction"), body),
            (path.replace("m.key.verification.key", "m%2ekey.verification.key"), body),
            (path + "&unexpected=", body),
            (path.replace("/v3/", "/r0/"), body),
            (path.replace("/v3/", "/v3/../v3/"), body),
            ("https://other.invalid" + path, body),
            ("\n" + path, body),
            (path, body.replace("native-public-key", "")),
        )
        async with onboarding_server() as server, sas_client(server) as client:
            for route, data in candidates:
                with (self.subTest(route=route), client.policy.sas(SCOPE),
                      self.assertRaises(MatrixSessionError)):
                    await client.send(method, route, data)
            self.assertEqual(server.requests, [])

    async def test_denies_other_events_when_sas_scope_is_active(self) -> None:
        """Given SAS authority; When sending non-passive or group-key events; Then deny locally."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event in ("m.room.encrypted", "m.room_key", "m.forwarded_room_key",
                          "m.room_key_request", "m.key.verification.start",
                          "m.key.verification.request", "m.key.verification.ready",
                          "m.key.verification.done", "m.secret.send"):
                request = Api.to_device("", event, key_message().as_dict(), SCOPE.request_id)
                with client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError):
                    await client.send(*request)
            self.assertEqual(server.requests, [])

    async def test_denies_room_mutations_when_onboarding_is_authenticated(self) -> None:
        """Given an authenticated client; When mutating room state/membership; Then no HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for method, route in (
                ("POST", "/createRoom"), ("POST", "/join/%21room%3Afixture.invalid"),
                ("PUT", "/rooms/%21room%3Afixture.invalid/state/m.room.encryption"),
                ("PUT", "/rooms/%21room%3Afixture.invalid/send/m.room.message/tx"),
                ("POST", "/login"), ("POST", "/keys/claim"),
            ):
                with client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError):
                    await client.send(method, "/_matrix/client/v3" + route, "{}")
            self.assertEqual(server.requests, [])

    async def test_denies_invalid_scopes_when_identity_or_transaction_is_wildcard(self) -> None:
        """Given invalid explicit scopes; When granting SAS authority; Then fail closed."""
        policy = MatrixOnboardingPolicy(ROOM_ID)
        for scope in (replace(SCOPE, peer_user_id="*"), replace(SCOPE, peer_device_id="*"),
                      replace(SCOPE, transaction_id=""), replace(SCOPE, request_id="..")):
            with self.assertRaises(MatrixSessionError), policy.sas(scope):
                raise AssertionError("Invalid scope was admitted")

    async def test_denies_multiple_recipients_when_only_one_sas_peer_is_authorized(self) -> None:
        """Given one peer; When a single envelope contains extra recipients; Then deny locally."""
        envelope = {"messages": {SCOPE.peer_user_id: {
            SCOPE.peer_device_id: {"transaction_id": SCOPE.transaction_id, "key": "public"},
            "OTHER": {"transaction_id": SCOPE.transaction_id, "key": "public"},
        }}}
        async with onboarding_server() as server, sas_client(server) as client:
            with client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError):
                await client.send("PUT", "/_matrix/client/v3/sendToDevice/m.key.verification.key/"
                                  + SCOPE.request_id, json.dumps(envelope))
            self.assertEqual(server.requests, [])
