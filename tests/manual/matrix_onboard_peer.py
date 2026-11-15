from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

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
    ToDeviceEvent,
)
from tests.manual.matrix_nio import KeysQueryResponse
from tests.manual.matrix_onboarding_nio import ToDeviceMessage
from tests.manual.matrix_state import MatrixIdentity

if TYPE_CHECKING:
    from tests.manual.matrix_onboarding_nio import MatrixPeer


class NativeSasPeer:
    """Drive an untouched installed SDK peer; retain only bounded native comparison evidence."""

    def __init__(self, peer: MatrixPeer, identity: MatrixIdentity) -> None:
        self.peer = peer
        self.identity = identity
        self.emoji: tuple[tuple[str, str], ...] = ()
        self.emoji_ready = asyncio.Event()
        self.confirm_release = asyncio.Event()
        self.confirm_release.set()
        self.confirmed = asyncio.Event()
        self.completed = asyncio.Event()
        self.local_mac_received = asyncio.Event()

    async def verify(self, user_id: str, device_id: str) -> None:
        self.emoji = ()
        self.emoji_ready.clear()
        self.confirmed.clear()
        self.completed.clear()
        self.local_mac_received.clear()
        try:
            async with asyncio.timeout(20):
                self.peer.client.users_for_key_query.add(user_id)
                queried = await self.peer.client.keys_query()
                assert isinstance(queried, KeysQueryResponse)
                response = await self.peer.refresh()
                transaction: str | None = None
                confirmed = False
                done_sent = False
                done_received = False
                while True:
                    await self.peer.client.send_to_device_messages()
                    for event in response.to_device_events:
                        assert isinstance(event, ToDeviceEvent)
                        if event.source.get("type") == "m.key.verification.request":
                            request = MatrixVerificationRequest.model_validate(
                                event.source["content"],
                            )
                            assert (event.sender, request.from_device) == (user_id, device_id)
                            assert "m.sas.v1" in request.methods
                            assert transaction is None
                            transaction = request.transaction_id
                            await self.peer.client.to_device(ToDeviceMessage(
                                "m.key.verification.ready", user_id, device_id,
                                MatrixVerificationReady(
                                    transaction_id=transaction,
                                    from_device=self.identity.device_id, methods=["m.sas.v1"],
                                ).model_dump(),
                            ))
                        if isinstance(event, KeyVerificationCancel):
                            return
                        if isinstance(event, KeyVerificationStart):
                            assert (event.sender, event.from_device) == (user_id, device_id)
                            assert transaction == event.transaction_id
                            await self.peer.client.accept_key_verification(transaction)
                        if isinstance(event, KeyVerificationKey):
                            assert transaction is not None
                            sas = self.peer.client.key_verifications[transaction]
                            self.emoji = tuple(sas.get_emoji())
                            self.emoji_ready.set()
                        if isinstance(event, KeyVerificationMac):
                            self.local_mac_received.set()
                        if event.source.get("type") == "m.key.verification.done":
                            done = MatrixVerificationDone.model_validate(event.source["content"])
                            assert done.transaction_id == transaction
                            assert self.peer.client.key_verifications[done.transaction_id].verified
                            done_received = True
                    if (not confirmed and self.emoji_ready.is_set()
                            and self.confirm_release.is_set()):
                        assert transaction is not None
                        await self.peer.client.confirm_short_auth_string(transaction)
                        confirmed = True
                        self.confirmed.set()
                    if (transaction is not None
                            and transaction in self.peer.client.key_verifications
                            and self.peer.client.key_verifications[transaction].verified):
                        if not done_sent:
                            await self.peer.client.to_device(ToDeviceMessage(
                                "m.key.verification.done", user_id, device_id,
                                MatrixVerificationDone(transaction_id=transaction).model_dump(),
                            ))
                            done_sent = True
                        if done_received:
                            self.completed.set()
                            return
                    response = await self.peer.full_sync()
        finally:
            for transaction, sas in tuple(self.peer.client.key_verifications.items()):
                if not sas.verified:
                    await self.peer.client.cancel_key_verification(transaction)
