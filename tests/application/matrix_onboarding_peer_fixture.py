from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationReady,
    MatrixVerificationRequest,
)
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationCancel,
    KeyVerificationKey,
    KeyVerificationMac,
    KeyVerificationStart,
    Sas,
    SasState,
    ToDeviceEvent,
)
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.manual.matrix_onboarding_nio import ToDeviceMessage

if TYPE_CHECKING:
    from tests.application.matrix_onboarding_verification_fixture import (
        MatrixOnboardingVerificationFixture,
    )
    from tests.manual.matrix_onboarding_nio import MatrixPeer


async def modern_remote(
    fixture: MatrixOnboardingVerificationFixture, peer: MatrixPeer, local_first: bool,
) -> None:
    handle = peer.client._handle_decrypt_to_device
    peer_wins = (peer.client.user_id, peer.client.device_id) < (
        fixture.sender.user_id, fixture.sender.device_id,
    )

    def receive(event: ToDeviceEvent) -> ToDeviceEvent | None:
        if fixture.simultaneous and isinstance(event, KeyVerificationStart):
            if peer_wins:
                return None
            candidate = peer.client.key_verifications[event.transaction_id]
            fixture.assertTrue(candidate.we_started_it)
            fixture.assertIs(candidate.state, SasState.created)
            del peer.client.key_verifications[event.transaction_id]
        return handle(event)

    with patch.object(peer.client, "_handle_decrypt_to_device", receive):
        await exchange(fixture, peer, local_first)


async def exchange(
    fixture: MatrixOnboardingVerificationFixture, peer: MatrixPeer, local_first: bool,
) -> None:
    fixture.emoji_ready.clear()
    fixture.peer_confirmed.clear()
    fixture.local_mac_received.clear()
    response = await peer.refresh()
    if fixture.prompts.initiator is not None:
        device = peer.client.device_store[fixture.sender.user_id][fixture.sender.device_id]
        await peer.client.start_key_verification(device)
        return
    transaction: str | None = None
    confirmed = False
    done_sent = False
    done_received = False
    while True:
        await peer.client.send_to_device_messages()
        for event in response.to_device_events:
            assert isinstance(event, ToDeviceEvent)
            if event.source.get("type") == "m.key.verification.request":
                request = MatrixVerificationRequest.model_validate(event.source["content"])
                fixture.assertEqual((event.sender, request.from_device),
                                    (fixture.sender.user_id, fixture.sender.device_id))
                fixture.assertIn("m.sas.v1", request.methods)
                fixture.requests.append(request)
                fixture.request_received.set()
                await fixture.ready_release.wait()
                transaction = request.transaction_id
                await peer.client.to_device(ToDeviceMessage(
                    "m.key.verification.ready", fixture.sender.user_id, fixture.sender.device_id,
                    MatrixVerificationReady(transaction_id=transaction,
                                            from_device=peer.client.device_id,
                                            methods=fixture.ready_methods).model_dump(),
                ))
                if fixture.simultaneous:
                    await fixture.local_start_sent.wait()
                if fixture.peer_starts or fixture.simultaneous:
                    device = peer.client.device_store[fixture.sender.user_id][
                        fixture.sender.device_id
                    ]
                    keys = peer.identity_keys
                    assert isinstance(device, OlmDevice)
                    sas = Sas(peer.client.user_id, peer.client.device_id, keys["ed25519"],
                              device, transaction_id=transaction)
                    peer.client.key_verifications[transaction] = sas
                    for _ in range(fixture.start_duplicates):
                        await peer.client.to_device(sas.start_verification())
                    fixture.peer_start_sent.set()
            if isinstance(event, KeyVerificationCancel):
                return
            if isinstance(event, KeyVerificationStart):
                fixture.assertEqual((event.sender, event.from_device),
                                    (fixture.sender.user_id, fixture.sender.device_id))
                fixture.assertEqual(transaction, event.transaction_id)
                if fixture.simultaneous and (
                    peer.client.user_id, peer.client.device_id,
                ) < (fixture.sender.user_id, fixture.sender.device_id):
                    continue
                assert transaction is not None
                await peer.client.accept_key_verification(transaction)
            if isinstance(event, KeyVerificationKey):
                fixture.emoji_ready.set()
            if not confirmed and (
                (isinstance(event, KeyVerificationKey) and not local_first)
                or (isinstance(event, KeyVerificationMac) and local_first)
            ):
                fixture.peer_mac_pending.set()
                await fixture.peer_mac_release.wait()
                assert transaction is not None
                await peer.client.confirm_short_auth_string(transaction)
                confirmed = True
                fixture.peer_confirmed.set()
            if event.source.get("type") == "m.key.verification.done":
                done = MatrixVerificationDone.model_validate(event.source["content"])
                fixture.assertEqual(done.transaction_id, transaction)
                fixture.assertTrue(peer.client.key_verifications[done.transaction_id].verified)
                fixture.peer_done_received.set()
                done_received = True
        if (transaction is not None and peer.client.key_verifications.get(transaction) is not None
                and peer.client.key_verifications[transaction].verified and not done_sent):
            fixture.peer_verified.set()
            await fixture.done_release.wait()
            await peer.client.to_device(ToDeviceMessage(
                "m.key.verification.done", fixture.sender.user_id, fixture.sender.device_id,
                MatrixVerificationDone(transaction_id=transaction).model_dump(),
            ))
            done_sent = True
        if done_received and done_sent:
            return
        response = await peer.full_sync()
