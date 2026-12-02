"""Narrow typing facade for installed, untyped nio; runtime objects are untouched SDK types."""

from collections.abc import Coroutine
from ssl import SSLContext
from typing import TYPE_CHECKING

from pydantic import JsonValue

if TYPE_CHECKING:
    class Database:
        def close(self) -> bool: ...
        def is_closed(self) -> bool: ...

    class SqliteStore:
        database: Database

    class Device:
        id: str
        ed25519: str
        curve25519: str
        verified: bool
        ignored: bool
        deleted: bool

    class DeviceStore:
        def __getitem__(self, user_id: str) -> dict[str, Device]: ...

    class OlmAccount:
        identity_keys: dict[str, str]

    class Olm:
        account: OlmAccount

    class Event:
        decrypted: bool
        source: dict[str, JsonValue]

    class RoomMessageText(Event):
        body: str
        formatted_body: str | None
        format: str | None

    class RoomKeyEvent:
        room_id: str

    class Timeline:
        events: list[Event]

    class RoomInfo:
        timeline: Timeline

    class Rooms:
        join: dict[str, RoomInfo]

    class SyncResponse:
        rooms: Rooms
        to_device_events: list[RoomKeyEvent | Event]

    class ErrorResponse:
        status_code: str | None

    class KeysUploadResponse: ...

    class KeysQueryResponse: ...

    class JoinedMembersResponse: ...

    class RoomSendResponse:
        event_id: str

    class ShareGroupSessionResponse:
        users_shared_with: set[tuple[str, str]]

    class WhoamiResponse:
        user_id: str

    class OlmUnverifiedDeviceError(Exception): ...

    class AsyncClientConfig:
        def __init__(
            self, *, store: type[SqliteStore], store_sync_tokens: bool,
            max_limit_exceeded: int, max_timeouts: int, request_timeout: float,
        ) -> None: ...

    class AsyncClient:
        store: SqliteStore | None
        olm: Olm | None
        device_store: DeviceStore
        should_upload_keys: bool
        should_query_keys: bool

        def __init__(
            self, homeserver: str, *, user: str, device_id: str, store_path: str,
            config: AsyncClientConfig, ssl: SSLContext,
        ) -> None: ...

        def restore_login(self, user_id: str, device_id: str, access_token: str) -> None: ...
        async def close(self) -> None: ...
        def sync(
            self, *, timeout: int, full_state: bool,
        ) -> Coroutine[None, None, SyncResponse | ErrorResponse]: ...
        async def keys_upload(self) -> KeysUploadResponse | ErrorResponse: ...
        async def keys_query(self) -> KeysQueryResponse | ErrorResponse: ...
        async def joined_members(self, room_id: str) -> JoinedMembersResponse | ErrorResponse: ...
        async def share_group_session(
            self, room_id: str, ignore_unverified_devices: bool = False,
        ) -> ShareGroupSessionResponse | ErrorResponse: ...
        async def room_send(
            self, room_id: str, message_type: str, content: dict[str, JsonValue], *, tx_id: str,
        ) -> RoomSendResponse | ErrorResponse: ...
        async def whoami(self) -> WhoamiResponse | ErrorResponse: ...
        def verify_device(self, device: Device) -> bool: ...
        def ignore_device(self, device: Device) -> bool: ...
else:
    from nio import (
        AsyncClient,
        AsyncClientConfig,
        ErrorResponse,
        JoinedMembersResponse,
        KeysQueryResponse,
        KeysUploadResponse,
        OlmUnverifiedDeviceError,
        RoomKeyEvent,
        RoomMessageText,
        RoomSendResponse,
        ShareGroupSessionResponse,
        SyncResponse,
        WhoamiResponse,
    )
    from nio.store import SqliteStore

__all__ = [
    "AsyncClient", "AsyncClientConfig", "ErrorResponse", "JoinedMembersResponse",
    "KeysQueryResponse", "KeysUploadResponse", "OlmUnverifiedDeviceError", "RoomKeyEvent",
    "RoomMessageText", "RoomSendResponse", "ShareGroupSessionResponse", "SqliteStore",
    "SyncResponse", "WhoamiResponse",
]
