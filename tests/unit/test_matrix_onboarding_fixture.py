import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import ClientConnectionError, ClientConnectorCertificateError, ClientSession
from pydantic import JsonValue

from tests.manual.matrix_nio import ErrorResponse, WhoamiResponse
from tests.manual.matrix_onboarding_nio import (
    DiscoveryInfoResponse,
    KeyVerificationStart,
    LoginInfoResponse,
    LoginResponse,
    ToDeviceMessage,
    ToDeviceResponse,
    UnknownToDeviceEvent,
    login_client,
    matrix_peer,
)
from tests.manual.matrix_onboarding_server import matrix_onboarding_server
from tests.manual.matrix_state import MatrixFault, MatrixIdentity
from tests.sources.tls_fixture import tls_certificate


class MatrixOnboardingFixtureTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = TemporaryDirectory(prefix="matrix-onboarding-", dir="runtime")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    async def test_retains_dedicated_device_when_discovery_login_is_restored(self) -> None:
        """Given a known account/peer; When logging in and restoring; Then retain one new device."""
        async with asyncio.timeout(10), matrix_onboarding_server() as server:
            account = server.account("sender")
            existing = server.provision_device(account, "PEER")
            async with login_client(server, account.user_id, "ENGINE") as client:
                discovered = await client.discovery_info()
                assert isinstance(discovered, DiscoveryInfoResponse)
                self.assertEqual(discovered.homeserver_url, server.url)
                self.assertEqual(account.user_id.split(":", 1)[1], server.url.split("//")[1])
                flows = await client.login_info()
                assert isinstance(flows, LoginInfoResponse)
                self.assertEqual(flows.flows, ["m.login.password"])
                response = await client.login(account.password, device_name="synthetic engine")
                assert isinstance(response, LoginResponse)
                identity = MatrixIdentity(response.user_id, response.device_id,
                                          response.access_token)
                self.assertIsNone(client.olm)
            async with login_client(server, account.user_id) as restored:
                restored.restore_login(identity.user_id, identity.device_id, identity.access_token)
                whoami = await restored.whoami()
                assert isinstance(whoami, WhoamiResponse)
                self.assertEqual(whoami.user_id, account.user_id)
            self.assertEqual(identity.device_id, "ENGINE")
            self.assertNotEqual(identity.access_token, existing.access_token)
            self.assertEqual(server.login_count, 1)
            self.assertEqual(len(server.identities), 2)
            self.assertTrue(server.login_attempted.is_set())
            self.assertNotIn(account.password, repr(server.onboarding_records))
            self.assertNotIn(identity.access_token, repr(server.onboarding_records))
            self.assertNotIn(server.url, repr(server.onboarding_records))

    async def test_selects_actual_origin_when_discovery_is_delegated(self) -> None:
        """Given two loopback origins; When discovery selects the other; Then nio returns it."""
        with tls_certificate(prefix="matrix-onboarding-") as tls:
            async with (matrix_onboarding_server(tls=tls) as first,
                        matrix_onboarding_server(tls=tls) as second):
                first.discovery_origin = second.url
                account = second.account("sender", mxid_server=first)
                async with login_client(first, account.user_id) as client:
                    response = await client.discovery_info()
                    assert isinstance(response, DiscoveryInfoResponse)
                    self.assertEqual(response.homeserver_url, second.url)
                    client.homeserver = response.homeserver_url
                    logged_in = await client.login(account.password)
                assert isinstance(logged_in, LoginResponse)
                self.assertEqual(logged_in.user_id, account.user_id)
                self.assertEqual(first.login_count, 0)
                self.assertEqual(second.login_count, 1)

    async def test_rejects_login_when_password_account_or_existing_device_is_invalid(self) -> None:
        """Given only synthetic credentials; When login is unauthorized; Then mint no session."""
        async with asyncio.timeout(10), matrix_onboarding_server() as server:
            account = server.account("sender")
            server.provision_device(account, "PEER")
            for user, password, device in (
                (account.user_id, "incorrect-synthetic", "NEW"),
                ("@unknown:fixture.invalid", account.password, "NEW"),
                (account.user_id, account.password, "PEER"),
            ):
                async with login_client(server, user, device) as client:
                    response = await client.login(password)
                assert isinstance(response, ErrorResponse)
                self.assertEqual(response.status_code, "M_FORBIDDEN")
            self.assertEqual(len(server.identities), 1)
            self.assertEqual(server.login_count, 0)
            self.assertEqual(server.login_attempt_count, 3)

    async def test_rejects_login_when_body_is_not_strict_password_shape(self) -> None:
        """Given a login endpoint; When fields are mistyped or extra; Then return safe bad JSON."""
        async with matrix_onboarding_server() as server, ClientSession() as client:
            account = server.account("sender")
            body = {"type": "m.login.password", "password": account.password,
                    "identifier": {"type": "m.id.user", "user": account.user_id}}
            for change in ({"password": 123}, {"unexpected": "value"}, {"type": "m.login.token"}):
                async with client.post(server.url + "/_matrix/client/v3/login", json=body | change,
                                       ssl=server.client_ssl_context) as response:
                    self.assertEqual(response.status, 400)
            self.assertEqual(server.login_count, 0)

    async def test_retains_new_device_when_login_ack_is_held_then_disconnected(self) -> None:
        """Given a lost-ACK gate; When login commits before disconnect; Then retain the identity."""
        async with asyncio.timeout(10), matrix_onboarding_server() as server:
            account = server.account("sender")
            fault = MatrixFault(hold=True, disconnect=True)
            server.onboarding_faults["login"] = fault
            async with login_client(server, account.user_id) as client:
                task = asyncio.create_task(client.login(account.password))
                try:
                    await fault.entered.wait()
                    self.assertTrue(server.login_attempted.is_set())
                    self.assertEqual(server.login_count, 1)
                    self.assertFalse(task.done())
                finally:
                    fault.release.set()
                with self.assertRaises(ClientConnectionError):
                    await task
            self.assertEqual(len(server.identities), 1)
            self.assertTrue(fault.finished.is_set())

    async def test_completes_direct_sas_when_real_peers_confirm_in_either_order(self) -> None:
        """Given independent nio stores; When direct SAS completes; Then both devices verify."""
        for local_first in (True, False):
            with self.subTest(local_first=local_first):
                async with asyncio.timeout(15), matrix_onboarding_server() as server:
                    account = server.account("sender")
                    peer_id = server.provision_device(account, "PEER")
                    observer_id = server.provision_device(account, "OBSERVER")
                    async with login_client(server, account.user_id) as login:
                        response = await login.login(account.password)
                    assert isinstance(response, LoginResponse)
                    sender_id = MatrixIdentity(response.user_id, response.device_id,
                                               response.access_token)
                    root = self.root / str(local_first)
                    root.mkdir()
                    async with (
                        matrix_peer(server, sender_id, root / "sender") as sender,
                        matrix_peer(server, peer_id, root / "peer") as peer,
                        matrix_peer(server, observer_id, root / "observer") as observer,
                    ):
                        await sender.refresh()
                        await peer.refresh()
                        device = peer.client.device_store[sender_id.user_id][sender_id.device_id]
                        await peer.client.start_key_verification(device)
                        transaction = next(iter(peer.client.key_verifications))
                        received = await sender.full_sync()
                        start = received.to_device_events[0]
                        assert isinstance(start, KeyVerificationStart)
                        self.assertEqual((start.sender, start.from_device, start.transaction_id),
                                         (peer_id.user_id, peer_id.device_id, transaction))
                        await sender.client.accept_key_verification(transaction)
                        await peer.full_sync()
                        await peer.client.send_to_device_messages()
                        await sender.full_sync()
                        await sender.client.send_to_device_messages()
                        await peer.full_sync()
                        local_sas = sender.client.key_verifications[transaction]
                        remote_sas = peer.client.key_verifications[transaction]
                        self.assertEqual(local_sas.get_emoji(), remote_sas.get_emoji())
                        self.assertEqual(len(local_sas.get_emoji()), 7)
                        self.assertFalse(local_sas.verified)
                        first, second = (sender, peer) if local_first else (peer, sender)
                        await first.client.confirm_short_auth_string(transaction)
                        await second.full_sync()
                        await second.client.confirm_short_auth_string(transaction)
                        await first.full_sync()
                        self.assertTrue(local_sas.verified)
                        self.assertTrue(remote_sas.verified)
                        self.assertTrue(device.verified)
                        self.assertTrue(sender.client.device_store[peer_id.user_id]["PEER"].verified)
                        self.assertEqual((await observer.full_sync()).to_device_events, [])
                        self.assertTrue(all(record.transaction_id == transaction
                                            for record in server.verification_records))
                        self.assertEqual(
                            {record.recipient for record in server.verification_records},
                            {(peer_id.user_id, "PEER"), (sender_id.user_id, sender_id.device_id)},
                        )
                        self.assertTrue(server.upload_entered.is_set())
                        self.assertTrue(server.sync_entered.is_set())
                        self.assertGreaterEqual(server.upload_count, 3)
                        self.assertGreater(server.sync_count, 3)
                        self.assertEqual(server.timeline_count, 0)

    async def test_preserves_unknown_events_when_sdk_parses_request_ready_done(self) -> None:
        """Given modern verification events; When syncing nio; Then characterize unknown parsing."""
        async with asyncio.timeout(15), matrix_onboarding_server() as server:
            sender_id = server.provision("sender", "SENDER")
            receiver_id = server.provision("receiver", "RECEIVER")
            async with (
                matrix_peer(server, sender_id, self.root / "sender") as sender,
                matrix_peer(server, receiver_id, self.root / "receiver") as receiver,
            ):
                for suffix in ("request", "ready", "done"):
                    content: dict[str, JsonValue] = {
                        "transaction_id": "modern-transaction", "from_device": "SENDER",
                    }
                    message = ToDeviceMessage("m.key.verification." + suffix, receiver_id.user_id,
                                              receiver_id.device_id, content)
                    await sender.client.to_device(message)
                    response = await receiver.full_sync()
                    event = response.to_device_events[0]
                    assert isinstance(event, UnknownToDeviceEvent)
                    self.assertEqual(event.type, message.type)
                    self.assertEqual(event.sender, sender_id.user_id)
                    self.assertEqual(event.source["content"], content)
                self.assertEqual(receiver.client.key_verifications, {})

    async def test_bounds_targeted_relay_when_lost_ack_is_retried(self) -> None:
        """Given a bounded queue; When retrying a lost ACK; Then deduplicate without misrouting."""
        async with asyncio.timeout(10), matrix_onboarding_server(limit=1) as server:
            sender_id = server.provision("sender", "SENDER")
            receiver_id = server.provision("receiver", "RECEIVER")
            async with (
                matrix_peer(server, receiver_id, self.root / "receiver") as receiver,
                login_client(server, sender_id.user_id) as sender,
            ):
                sender.restore_login(sender_id.user_id, sender_id.device_id, sender_id.access_token)
                for event_type, device, from_device, code in (
                    ("m.room.message", "RECEIVER", "SENDER", "M_UNRECOGNIZED"),
                    ("m.key.verification.done", "MISSING", "SENDER", "M_NOT_FOUND"),
                    ("m.key.verification.done", "RECEIVER", "FORGED", "M_FORBIDDEN"),
                ):
                    result = await sender.to_device(ToDeviceMessage(
                        event_type, receiver_id.user_id, device,
                        {"transaction_id": "bounded", "from_device": from_device},
                    ))
                    assert isinstance(result, ErrorResponse)
                    self.assertEqual(result.status_code, code)
                message = ToDeviceMessage("m.key.verification.done", receiver_id.user_id,
                                          "RECEIVER", {"transaction_id": "bounded"})
                fault = MatrixFault(disconnect=True)
                server.onboarding_faults["verification"] = fault
                with self.assertRaises(ClientConnectionError):
                    await sender.to_device(message, tx_id="lost-ack")
                server.onboarding_faults.clear()
                self.assertIsInstance(await sender.to_device(message, tx_id="lost-ack"),
                                      ToDeviceResponse)
                overflow = await sender.to_device(message, tx_id="overflow")
                assert isinstance(overflow, ErrorResponse)
                self.assertEqual(overflow.status_code, "M_RESOURCE_LIMIT_EXCEEDED")
                self.assertEqual(len((await receiver.full_sync()).to_device_events), 1)
                self.assertEqual(len(server.verification_records), 1)
                self.assertEqual(len(server.records), 1)
                self.assertEqual(len(server.onboarding_records), 1)

    async def test_rejects_discovery_when_fixture_ca_is_untrusted(self) -> None:
        """Given verified loopback TLS; When trusting only system roots; Then reject discovery."""
        async with matrix_onboarding_server() as server, ClientSession() as client:
            with self.assertRaises(ClientConnectorCertificateError):
                await client.get(server.url + "/.well-known/matrix/client")
            self.assertEqual(server.request_count, 0)
