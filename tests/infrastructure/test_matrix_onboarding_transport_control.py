import asyncio
import json
from unittest import IsolatedAsyncioTestCase

from pydantic import JsonValue

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import Api, ToDeviceMessage, ToDeviceResponse
from tests.infrastructure.matrix_onboarding_control_fixture import CONTROL_CONTENTS
from tests.infrastructure.test_matrix_onboarding_transport_sas import SCOPE, sas_client
from tests.infrastructure.test_matrix_onboarding_transport_support import onboarding_server


class MatrixOnboardingControlTests(IsolatedAsyncioTestCase):
    async def _assert_control_sent(self, event_type: str) -> None:
        message = ToDeviceMessage(event_type, SCOPE.peer_user_id, SCOPE.peer_device_id,
                                  CONTROL_CONTENTS[event_type])
        async with onboarding_server() as server, sas_client(server) as client:
            with client.policy.sas(SCOPE):
                response = await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertIsInstance(response, ToDeviceResponse)
            self.assertEqual(len(server.requests), 1)
            request = server.requests[0]
            self.assertEqual(request.method, "PUT")
            self.assertEqual(request.path, "/_matrix/client/v3/sendToDevice/" + event_type
                             + "/" + SCOPE.request_id)
            self.assertEqual(json.loads(request.body), message.as_dict())
            self.assertEqual(request.headers.get("Authorization"), "Bearer private-token")

    async def test_allows_request_when_peer_and_both_transactions_are_scoped(self) -> None:
        """Given a timestamped Request; When the owning task sends; Then TLS receives it exactly."""
        await self._assert_control_sent("m.key.verification.request")

    async def test_allows_ready_when_peer_and_both_transactions_are_scoped(self) -> None:
        """Given Ready with mixed methods; When the owner sends; Then TLS preserves all methods."""
        await self._assert_control_sent("m.key.verification.ready")

    async def test_allows_done_when_peer_and_both_transactions_are_scoped(self) -> None:
        """Given transaction-only Done; When the owning task sends; Then TLS receives it exactly."""
        await self._assert_control_sent("m.key.verification.done")

    async def test_denies_controls_when_scope_is_absent(self) -> None:
        """Given no authority; When sending any control type; Then no request reaches TLS."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id, content)
                with self.subTest(event=event), self.assertRaises(MatrixSessionError):
                    await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_scope_has_expired(self) -> None:
        """Given revoked scope; When sending any control type; Then no request reaches TLS."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                with client.policy.sas(SCOPE):
                    message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id,
                                              content)
                with self.subTest(event=event), self.assertRaises(MatrixSessionError):
                    await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_another_task_inherits_scope(self) -> None:
        """Given task-owned scope; When a child task sends controls; Then deny before HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id, content)
                with (self.subTest(event=event), client.policy.sas(SCOPE),
                      self.assertRaises(MatrixSessionError)):
                    await asyncio.create_task(client.to_device(message, tx_id=SCOPE.request_id))
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_recipient_differs_or_is_wildcard(self) -> None:
        """Given one exact peer; When another or wildcard recipient is used; Then deny HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                for user, device in (("@other:fixture.invalid", SCOPE.peer_device_id),
                                     (SCOPE.peer_user_id, "OTHER"), ("*", SCOPE.peer_device_id),
                                     (SCOPE.peer_user_id, "*")):
                    message = ToDeviceMessage(event, user, device, content)
                    with (self.subTest(event=event, user=user, device=device),
                          client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError)):
                        await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_verification_transaction_differs(self) -> None:
        """Given exact HTTP scope; When the content names another flow; Then deny before HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id,
                                          content | {"transaction_id": SCOPE.request_id})
                with (self.subTest(event=event), client.policy.sas(SCOPE),
                      self.assertRaises(MatrixSessionError)):
                    await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_http_transaction_differs_or_is_implicit(self) -> None:
        """Given a scoped flow; When HTTP uses another or generated ID; Then deny before HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id, content)
                for request_id in ("unrelated", SCOPE.transaction_id, None):
                    with (self.subTest(event=event, request_id=request_id),
                          client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError)):
                        await client.to_device(message, tx_id=request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_content_is_missing_extra_or_wrong_type(self) -> None:
        """Given exact scope; When required wire fields are malformed; Then deny before HTTP."""
        invalid_fields: dict[str, tuple[JsonValue, ...]] = {
            "transaction_id": ("", 1, False), "from_device": ("", 1, False),
            "methods": ([], "m.sas.v1", [""], [1], ["m.sas.v1", None], {}),
            "timestamp": (True, 1.5, "1794700800000", "", [], {}),
        }
        extra_fields: dict[str, JsonValue] = {
            "unexpected": True, "m.relates_to": {"event_id": "$room-event"},
        }
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                candidates = [(f"missing {missing}", {key: value for key, value in content.items()
                                                     if key != missing}) for missing in content]
                candidates.extend((f"{key}={value!r}", content | {key: value})
                                  for key in content for value in (None, *invalid_fields[key]))
                candidates.extend((f"extra {key}", content | {key: value})
                                  for key, value in extra_fields.items())
                for label, malformed in candidates:
                    message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id,
                                              malformed)
                    with (self.subTest(event=event, case=label), client.policy.sas(SCOPE),
                          self.assertRaises(MatrixSessionError)):
                        await client.to_device(message, tx_id=SCOPE.request_id)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_envelope_shape_is_invalid(self) -> None:
        """Given exact scope; When the body is not a strict to-device envelope; Then deny HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event in CONTROL_CONTENTS:
                for body in ("not-json", "null", "[]", "{}", '{"messages": []}',
                             json.dumps({"messages": {SCOPE.peer_user_id: []}}),
                             json.dumps({"messages": {SCOPE.peer_user_id: {
                                 SCOPE.peer_device_id: [],
                             }}})):
                    with (self.subTest(event=event, body=body), client.policy.sas(SCOPE),
                          self.assertRaises(MatrixSessionError)):
                        await client.send("PUT", "/_matrix/client/v3/sendToDevice/" + event
                                          + "/" + SCOPE.request_id, body)
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_envelope_has_multiple_recipients(self) -> None:
        """Given one exact peer; When extra users/devices share the envelope; Then deny HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                for user, device in ((SCOPE.peer_user_id, "OTHER"),
                                     ("@other:fixture.invalid", SCOPE.peer_device_id),
                                     ("*", SCOPE.peer_device_id), (SCOPE.peer_user_id, "*")):
                    envelope = {"messages": {SCOPE.peer_user_id: {SCOPE.peer_device_id: content}}}
                    envelope["messages"].setdefault(user, {})[device] = content
                    with (self.subTest(event=event, user=user, device=device),
                          client.policy.sas(SCOPE), self.assertRaises(MatrixSessionError)):
                        await client.send("PUT", "/_matrix/client/v3/sendToDevice/" + event
                                          + "/" + SCOPE.request_id, json.dumps(envelope))
            self.assertEqual(server.requests, [])

    async def test_denies_controls_when_endpoint_or_query_is_aliased(self) -> None:
        """Given exact control content; When a noncanonical endpoint is used; Then deny HTTP."""
        async with onboarding_server() as server, sas_client(server) as client:
            for event, content in CONTROL_CONTENTS.items():
                message = ToDeviceMessage(event, SCOPE.peer_user_id, SCOPE.peer_device_id, content)
                method, path, body = Api.to_device("", event, message.as_dict(), SCOPE.request_id)
                for route in (path.replace(SCOPE.request_id, "%68ttp-transaction"),
                              path.replace("m.key.", "m%2ekey."), path + "&unexpected=",
                              path.replace("/v3/", "/r0/"), path.replace("/v3/", "/v3/../v3/"),
                              "https://other.invalid" + path, path + "#fragment", "\n" + path):
                    with (self.subTest(event=event, route=route), client.policy.sas(SCOPE),
                          self.assertRaises(MatrixSessionError)):
                        await client.send(method, route, body)
            self.assertEqual(server.requests, [])
