import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from tests.manual.matrix_nio import (
    AsyncClient,
    AsyncClientConfig,
    JoinedMembersResponse,
    KeysQueryResponse,
    KeysUploadResponse,
    RoomKeyEvent,
    SqliteStore,
    SyncResponse,
)
from tests.manual.matrix_server import MatrixServer
from tests.manual.matrix_state import MatrixIdentity


class MatrixPeer:
    def __init__(self, client: AsyncClient, room_id: str) -> None:
        self.client = client
        self.room_id = room_id
        self.room_key_count = 0

    @property
    def identity_keys(self) -> dict[str, str]:
        assert self.client.olm is not None
        return dict(self.client.olm.account.identity_keys)

    async def full_sync(self, *, deadline: float = 2) -> SyncResponse:
        """Bound full-state sync externally because nio explicitly overrides its timeout to zero."""
        async with asyncio.timeout(deadline):
            response = await self.client.sync(timeout=0, full_state=True)
        if not isinstance(response, SyncResponse):
            raise AssertionError("Synthetic Matrix peer sync failed")
        self.room_key_count += sum(isinstance(event, RoomKeyEvent)
                                   for event in response.to_device_events)
        return response

    async def refresh(self) -> SyncResponse:
        async with asyncio.timeout(5):
            response = await self.full_sync()
            members = await self.client.joined_members(self.room_id)
            if not isinstance(members, JoinedMembersResponse):
                raise AssertionError("Synthetic Matrix peer member refresh failed")
            if self.client.should_query_keys:
                queried = await self.client.keys_query()
                if not isinstance(queried, KeysQueryResponse):
                    raise AssertionError("Synthetic Matrix peer key query failed")
            return response


@asynccontextmanager
async def matrix_peer(
    server: MatrixServer, identity: MatrixIdentity, store_path: Path,
) -> AsyncIterator[MatrixPeer]:
    """Open real nio SQLite; reuse identity/path on reopen to retain keys."""
    await asyncio.to_thread(store_path.mkdir, exist_ok=True)
    client = AsyncClient(
        server.url, user=identity.user_id, device_id=identity.device_id,
        store_path=str(store_path), ssl=server.client_ssl_context,
        config=AsyncClientConfig(
            store=SqliteStore, store_sync_tokens=True, max_limit_exceeded=0,
            max_timeouts=0, request_timeout=2,
        ),
    )
    try:
        client.restore_login(identity.user_id, identity.device_id, identity.access_token)
        peer = MatrixPeer(client, server.room_id)
        async with asyncio.timeout(5):
            if client.should_upload_keys:
                response = await client.keys_upload()
                if not isinstance(response, KeysUploadResponse):
                    raise AssertionError("Synthetic Matrix peer key upload failed")
            await peer.refresh()
        yield peer
    finally:
        try:
            await client.close()
        finally:
            if client.store is not None:
                client.store.database.close()
