import asyncio
import json
import ssl
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from pydantic import JsonValue

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure import matrix_api as nio
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import (
    MatrixSharePermit,
    MatrixTransportPolicy,
)
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_transport_fixture import (
    encrypted_content,
    encrypted_keyshare,
    guarded_client,
    held_http_close,
    redirect_server,
)
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server
from tests.manual.matrix_state import MatrixFault


class MatrixTransportTests(IsolatedAsyncioTestCase):
    @patch.dict("os.environ", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="",
                https_proxy="http://127.0.0.1:9", no_proxy="")
    async def test_authenticates_when_bootstrap_has_no_store(self) -> None:
        """Given bootstrap; When calling public SDK whoami; Then use verified TLS and identity."""
        async with matrix_server() as server, guarded_client(server) as client:
            response = await client.whoami()
            self.assertIsInstance(response, nio.WhoamiResponse)
            self.assertEqual(server.request_count, 1)
            self.assertIsNone(client.store)

    async def test_preserves_raw_signed_json_when_using_direct_api(self) -> None:
        """Given a raw query; When parsing/receiving its response; Then retain original JSON."""
        with TemporaryDirectory() as directory:
            async with matrix_server() as server, guarded_client(server) as client:
                identity = server.provision("peer", "PEER")
                async with matrix_peer(server, identity, Path(directory)):
                    request = nio.Api.keys_query(client.access_token, {identity.user_id})
                    response = await client.send(*request)
                    raw = await response.read()
                    parsed = await client.create_matrix_response(nio.KeysQueryResponse, response)
                    await client.receive_response(parsed)
                    expected = server.device_keys[(identity.user_id, identity.device_id)]
                    devices = {identity.user_id: {identity.device_id: expected.model_dump()}}
                    self.assertEqual(json.loads(raw)["device_keys"], devices)
                    self.assertEqual(await response.read(), raw)

    async def test_rejects_tls_when_ca_is_untrusted(self) -> None:
        """Given private CA; When using system roots; Then reject before HTTP and redact error."""
        tls = ssl.create_default_context()
        async with matrix_server() as server, guarded_client(server, tls=tls) as client:
            with self.assertRaises(MatrixSessionError) as caught:
                await client.whoami()
            self.assertNotIn(server.url, str(caught.exception))
            self.assertEqual(server.request_count, 0)

    async def test_rejects_configuration_when_tls_or_timeout_is_unsafe(self) -> None:
        """Given unsafe TLS/budgets; When constructing transport; Then fail without HTTP."""
        async with matrix_server() as server:
            async with guarded_client(server) as reference:
                for timeout in (0, -1, float("inf"), float("nan")):
                    with self.subTest(timeout=timeout), self.assertRaises(MatrixSessionError):
                        GuardedMatrixClient(replace(reference.settings, timeout_seconds=timeout),
                                            MatrixTransportPolicy(server.room_id))
                context = ssl.create_default_context()
                context.check_hostname = False
                with self.assertRaises(MatrixSessionError):
                    GuardedMatrixClient(replace(reference.settings, ssl_context=context),
                                        MatrixTransportPolicy(server.room_id))
            self.assertEqual(server.request_count, 0)

    async def test_stops_when_response_redirects(self) -> None:
        """Given a real TLS redirect; When whoami responds 307; Then never follow Location."""
        async with redirect_server() as (server, tls):
            connection = MatrixConnection(server.url, "@sender:fixture.invalid", "SENDER",
                                          "synthetic-token", "k" * 32)
            async with GuardedMatrixClient(
                MatrixTransportConfig(connection, 2, tls),
                MatrixTransportPolicy("!room:fixture.invalid"),
            ) as client:
                with self.assertRaises(MatrixSessionError):
                    await client.whoami()
                self.assertEqual(server.requests, 1)

    async def test_attempts_once_when_server_rate_limits_or_disconnects(self) -> None:
        """Given 429/disconnected GET; When SDK whoami runs; Then exactly one wire attempt."""
        for fault in (MatrixFault(status=429), MatrixFault(disconnect=True)):
            async with matrix_server() as server, guarded_client(server) as client:
                server.faults["whoami"] = fault
                with self.assertRaises(MatrixSessionError):
                    await client.whoami()
                self.assertEqual(server.request_count, 1)

    async def test_bounds_sync_when_sdk_requests_zero_timeout(self) -> None:
        """Given held full-state sync; When SDK passes zero; Then enforce positive HTTP budget."""
        async with matrix_server() as server, guarded_client(server, timeout=0.05) as client:
            server.faults["sync"] = MatrixFault(hold=True)
            with self.assertRaises(MatrixSessionError):
                async with asyncio.timeout(1):
                    await client.sync(timeout=0, full_state=True)
            self.assertEqual(server.request_count, 1)

    async def test_denies_room_egress_when_route_or_envelope_is_not_approved(self) -> None:
        """Given armed native ciphertext; When route/envelope differs; Then emit zero HTTP."""
        async with matrix_server() as server, guarded_client(server) as client:
            permit, content = encrypted_content(server.room_id)
            method, path, data = nio.Api.room_send("", server.room_id, "m.room.encrypted", content,
                                               permit.transaction_id)
            candidates = [(path, data), (path.replace("m.room.encrypted", "m.reaction"), data),
                          (path.replace("m.room.encrypted", "m.room.message"), data),
                          (path.replace("approved-tx", "other"), data),
                          (path.replace("loopback", "another"), data),
                          (path + "&user_id=%40other%3Afixture.invalid", data)]
            for field in ("algorithm", "session_id", "sender_key", "device_id"):
                candidates.append((path, json.dumps(content | {field: "different"})))
            candidates.append((path, json.dumps(content | {"ciphertext": ""})))
            candidates.append((path, json.dumps(content | {"body": "private-body"})))
            for index, (route, body) in enumerate(candidates):
                with self.subTest(index=index), client.policy.attempt():
                    if index:
                        client.policy.arm_room(permit)
                    with self.assertRaises(MatrixSessionError):
                        await client.send(method, route, body)
            self.assertEqual(server.request_count, 0)

    async def test_sends_only_once_when_native_megolm_envelope_matches_permit(self) -> None:
        """Given native Megolm; When an exact one-shot permit matches; Then send ciphertext only."""
        async with matrix_server() as server, guarded_client(server) as client:
            permit, content = encrypted_content(server.room_id)
            request = nio.Api.room_send("", server.room_id, "m.room.encrypted", content,
                                    permit.transaction_id)
            with client.policy.attempt():
                client.policy.arm_room(permit)
                response = await client.send(*request)
                self.assertEqual(response.status, 200)
                with self.assertRaises(MatrixSessionError):
                    await client.send(*request)
            self.assertEqual(server.request_count, 1)
            self.assertNotIn("private-native-plaintext", repr(server.timeline))

    async def test_disarms_when_attempt_exits_or_another_task_uses_permit(self) -> None:
        """Given an armed attempt; When another task tries egress; Then deny and clear gates."""
        async with matrix_server() as server, guarded_client(server) as client:
            permit, content = encrypted_content(server.room_id)
            request = nio.Api.room_send("", server.room_id, "m.room.encrypted", content,
                                    permit.transaction_id)
            with client.policy.attempt():
                client.policy.arm_room(permit)
                with self.assertRaises(MatrixSessionError):
                    await asyncio.create_task(client.send(*request))
            with self.assertRaises(MatrixSessionError):
                await client.send(*request)
            self.assertEqual(server.request_count, 0)

    async def test_denies_keyshare_when_unarmed_or_recipients_exceed_authorized_set(self) -> None:
        """Given authorized recipient E; When keyshare recipients differ; Then no HTTP."""
        async with matrix_server() as server, guarded_client(server) as client:
            envelope: JsonValue = {
                "algorithm": "m.olm.v1.curve25519-aes-sha2", "sender_key": "sender",
                "ciphertext": {"recipient": {"type": 0, "body": "synthetic-rejected"}},
            }
            for index, (user, device) in enumerate((
                ("@peer:fixture.invalid", "PEER"), ("@peer:fixture.invalid", "*"), ("*", "PEER"),
                ("@outsider:fixture.invalid", "PEER"), ("@peer:fixture.invalid", "OTHER"),
            )):
                with client.policy.attempt():
                    if index:
                        client.policy.arm_sharing(MatrixSharePermit(
                            frozenset({("@peer:fixture.invalid", "PEER")}), "sender",
                        ))
                    request = nio.Api.to_device("", "m.room.encrypted", {
                        "messages": {user: {device: envelope}},
                    }, "share-tx")
                    with self.assertRaises(MatrixSessionError):
                        await client.send(*request)
            self.assertEqual(server.request_count, 0)

    async def test_persists_account_when_upload_is_about_to_enter_http(self) -> None:
        """Given a durable callback; When uploading keys; Then save before first wire request."""
        async with matrix_server() as server:
            saved: list[int] = []
            async def save() -> None:
                saved.append(server.request_count)
            async with guarded_client(server, save=save) as client:
                await client.send("POST", "/_matrix/client/v3/keys/upload", "{}")
                self.assertEqual(saved, [0])
                self.assertEqual(server.request_count, 1)

    async def test_propagates_callback_fault_when_upload_has_not_entered_http(self) -> None:
        """Given failed durability; When uploading; Then preserve fault identity and zero wire."""
        async with matrix_server() as server:
            failure = RuntimeError("synthetic-storage-failure")
            async def save() -> None:
                raise failure
            async with guarded_client(server, save=save) as client:
                with self.assertRaises(RuntimeError) as caught:
                    await client.send("POST", "/_matrix/client/v3/keys/upload", "{}")
                self.assertIs(caught.exception, failure)
                self.assertEqual(server.request_count, 0)

    async def test_denies_unknown_routes_when_no_explicit_authority_exists(self) -> None:
        """Given default deny; When requesting unknown/mutating routes; Then emit no HTTP."""
        async with matrix_server() as server, guarded_client(server) as client:
            for method, path in (("POST", "/_matrix/client/v3/login"),
                                 ("POST", "/_matrix/client/v3/keys/upload"),
                                 ("PUT", "/_matrix/client/v3/rooms/x/state/m.room.encryption"),
                                 ("GET", "https://127.0.0.1/account/whoami")):
                with self.subTest(path=path), self.assertRaises(MatrixSessionError):
                    await client.send(method, path, "{}")
            self.assertEqual(server.request_count, 0)

    async def test_closes_when_owned_session_has_been_used(self) -> None:
        """Given used HTTP resources; When closing twice; Then close permanently without leaks."""
        async with matrix_server() as server:
            async with guarded_client(server) as client:
                await client.whoami()
                session = client.client_session
                assert session is not None
            await client.close()
            self.assertTrue(session.closed)
            with self.assertRaises(MatrixSessionError):
                await client.whoami()

    async def test_drains_close_when_cancellation_repeats(self) -> None:
        """Given held close; When cancelled twice; Then drain before cancellation escapes."""
        async with matrix_server() as server, guarded_client(server) as client:
            await client.whoami()
            session = client.client_session
            assert session is not None
            async with held_http_close() as gate:
                task = asyncio.create_task(client.close())
                await gate.entered.wait()
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(session.closed)

    async def test_allows_keyshare_when_native_olm_recipients_are_authorized(self) -> None:
        """Given native Olm; When recipients are within E; Then handle the direct SDK response."""
        async with matrix_server() as server, guarded_client(server) as client:
            server.provision("peer", "PEER")
            permit, content = encrypted_keyshare()
            with client.policy.attempt():
                client.policy.arm_sharing(permit)
                request = nio.Api.to_device("", "m.room.encrypted", content, "share")
                response = await client.send(*request)
                message = nio.ToDeviceMessage("m.room.encrypted", *min(permit.recipients), {})
                parsed = await client.create_matrix_response(
                    nio.ToDeviceResponse, response, (message,),
                )
                await client.receive_response(parsed)
                self.assertIsInstance(parsed, nio.ToDeviceResponse)
                self.assertEqual(server.request_count, 1)
