from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping
from dataclasses import dataclass
from ssl import SSLContext

from aiohttp import ClientResponse, ClientSession
from pydantic import JsonValue

from relay_engine.infrastructure.matrix_store_api import DeviceStore as DeviceStore
from relay_engine.infrastructure.matrix_store_api import MatrixStore as MatrixStore
from relay_engine.infrastructure.matrix_store_api import OlmAccount as OlmAccount

class OutboundGroupSession:
    shared: bool
    users_shared_with: set[tuple[str, str]]
    def __init__(self) -> None: ...
    @property
    def id(self) -> str: ...
    @property
    def session_key(self) -> str: ...
    def encrypt(self, plaintext: str) -> str: ...

class Session: ...

class SessionStore:
    def get(self, sender_key: str) -> Session | None: ...

class MatrixRoom:
    encrypted: bool
    members_synced: bool
    users: dict[str, MatrixUser]

class MatrixUser:
    invited: bool

class Olm:
    account: OlmAccount
    session_store: SessionStore
    device_store: DeviceStore
    outbound_group_sessions: dict[str, OutboundGroupSession]
    def save_account(self, account: OlmAccount | None = ...) -> None: ...
    def create_outbound_group_session(self, room_id: str) -> None: ...
    def share_group_session_parallel(
        self, room_id: str, users: list[str], ignore_unverified_devices: bool = ...,
    ) -> Iterator[tuple[set[tuple[str, str]], dict[str, JsonValue]]]: ...

@dataclass(frozen=True)
class AsyncClientConfig:
    store: Callable[[str, str, str, str, str], MatrixStore] | None = ...
    encryption_enabled: bool = ...
    store_name: str = ...
    pickle_key: str = ...
    store_sync_tokens: bool = ...
    custom_headers: dict[str, str] | None = ...
    max_limit_exceeded: int | None = ...
    max_timeouts: int | None = ...
    request_timeout: float = ...

class Response:
    transport_response: ClientResponse | None

class ErrorResponse(Response):
    status_code: str | int | None

class WhoamiResponse(Response):
    user_id: str
    device_id: str | None
    is_guest: bool | None

class KeysQueryResponse(Response):
    device_keys: dict[str, JsonValue]
    failures: dict[str, JsonValue]

class KeysUploadResponse(Response): ...
class KeysClaimResponse(Response):
    one_time_keys: dict[str, JsonValue]
    failures: dict[str, JsonValue]
class RoomMember:
    user_id: str
class JoinedMembersResponse(Response):
    members: list[RoomMember]
class RoomGetStateEventResponse(Response):
    content: dict[str, JsonValue]
class SyncResponse(Response):
    next_batch: str
class ToDeviceResponse(Response): ...
class ShareGroupSessionResponse(Response):
    users_shared_with: set[tuple[str, str]]
class RoomSendResponse(Response):
    event_id: str

class ToDeviceMessage:
    def __init__(
        self, type: str, recipient: str, recipient_device: str, content: dict[str, JsonValue],
    ) -> None: ...
    def as_dict(self) -> dict[str, JsonValue]: ...

class Api:
    @staticmethod
    def to_canonical_json(content_dict: dict[str, JsonValue]) -> str: ...
    @staticmethod
    def keys_query(
        access_token: str, user_set: Iterable[str], token: str | None = ...,
    ) -> tuple[str, str, str]: ...
    @staticmethod
    def keys_claim(
        access_token: str, user_set: Mapping[str, Iterable[str]],
    ) -> tuple[str, str, str]: ...
    @staticmethod
    def joined_members(access_token: str, room_id: str) -> tuple[str, str]: ...
    @staticmethod
    def to_device(
        access_token: str, event_type: str, content: dict[str, JsonValue], tx_id: str,
    ) -> tuple[str, str, str]: ...
    @staticmethod
    def room_send(
        access_token: str, room_id: str, event_type: str, body: dict[str, JsonValue], tx_id: str,
    ) -> tuple[str, str, str]: ...
    @staticmethod
    def whoami(access_token: str) -> tuple[str, str]: ...
    @staticmethod
    def room_get_state_event(
        access_token: str, room_id: str, event_type: str, state_key: str = ...,
    ) -> tuple[str, str]: ...

class AsyncClient:
    client_session: ClientSession | None
    config: AsyncClientConfig
    access_token: str
    user_id: str
    device_id: str
    store: MatrixStore | None
    olm: Olm | None
    rooms: dict[str, MatrixRoom]
    device_store: DeviceStore
    should_upload_keys: bool
    def __init__(
        self, homeserver: str, user: str = ..., device_id: str | None = ...,
        store_path: str | None = ..., config: AsyncClientConfig | None = ...,
        ssl: bool | SSLContext | None = ..., proxy: str | None = ...,
    ) -> None: ...
    def restore_login(self, user_id: str, device_id: str, access_token: str) -> None: ...
    def send(
        self, method: str, path: str, data: str | None = ...,
        headers: dict[str, str] | None = ..., trace_context: JsonValue = ...,
        timeout: float | None = ...,
    ) -> Coroutine[None, None, ClientResponse]: ...
    async def close(self) -> None: ...
    async def whoami(self) -> WhoamiResponse | ErrorResponse: ...
    def sync(
        self, timeout: int | None = ..., *, full_state: bool | None = ...,
    ) -> Coroutine[None, None, SyncResponse | ErrorResponse]: ...
    async def create_matrix_response(
        self, response_class: type[Response], transport_response: ClientResponse,
        data: tuple[str | ToDeviceMessage | set[tuple[str, str]], ...] | None = ...,
    ) -> Response: ...
    async def receive_response(self, response: Response) -> None: ...
    async def _handle_to_device(self, response: SyncResponse) -> None: ...
    async def keys_upload(self) -> KeysUploadResponse | ErrorResponse: ...
    async def joined_members(self, room_id: str) -> JoinedMembersResponse | ErrorResponse: ...
    async def room_get_state_event(
        self, room_id: str, event_type: str, state_key: str = ...,
    ) -> RoomGetStateEventResponse | ErrorResponse: ...
    def encrypt(
        self, room_id: str, message_type: str, content: dict[str, JsonValue],
    ) -> tuple[str, dict[str, JsonValue]]: ...
