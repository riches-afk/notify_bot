from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationCancel,
    KeyVerificationKey,
    KeyVerificationMac,
)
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
        async with asyncio.timeout(20):
            await self.peer.refresh()
            device = self.peer.client.device_store[user_id][device_id]
            await self.peer.client.start_key_verification(device)
            transaction = next(reversed(self.peer.client.key_verifications))
            confirmed = False
            while True:
                response = await self.peer.full_sync()
                await self.peer.client.send_to_device_messages()
                for event in response.to_device_events:
                    if isinstance(event, KeyVerificationCancel):
                        return
                    if isinstance(event, KeyVerificationKey):
                        sas = self.peer.client.key_verifications[transaction]
                        self.emoji = tuple(sas.get_emoji())
                        self.emoji_ready.set()
                    if isinstance(event, KeyVerificationMac):
                        self.local_mac_received.set()
                if (not confirmed and self.emoji_ready.is_set()
                        and self.confirm_release.is_set()):
                    await self.peer.client.confirm_short_auth_string(transaction)
                    confirmed = True
                    self.confirmed.set()
                if self.peer.client.key_verifications[transaction].verified:
                    self.completed.set()
                    return
