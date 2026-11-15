"""Typing for verified installed nio APIs; runtime clients and SAS objects remain untouched."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import JsonValue

from tests.manual.matrix_nio import AsyncClient as BaseClient
from tests.manual.matrix_nio import AsyncClientConfig as BaseConfig
from tests.manual.matrix_nio import ErrorResponse
from tests.manual.matrix_peer import MatrixPeer as BasePeer
from tests.manual.matrix_server import MatrixServer
from tests.manual.matrix_state import MatrixIdentity

if TYPE_CHECKING:
    from tests.manual.matrix_nio import Device

    class DiscoveryInfoResponse:
        homeserver_url: str

    class LoginInfoResponse:
        flows: list[str]

    class LoginResponse:
        user_id: str
        device_id: str
        access_token: str

    class KeyVerificationStart:
        sender: str
        from_device: str
        transaction_id: str

    class UnknownToDeviceEvent:
        sender: str
        type: str
        source: dict[str, JsonValue]

    class ToDeviceMessage:
        type: str

        def __init__(
            self, type: str, recipient: str, recipient_device: str, content: dict[str, JsonValue],
        ) -> None: ...

    class Sas:
        verified: bool

        def get_emoji(self) -> list[tuple[str, str]]: ...

    class ToDeviceResponse: ...

    class AsyncClientConfig(BaseConfig):
        def __init__(
            self, *, encryption_enabled: bool, max_limit_exceeded: int, max_timeouts: int,
            request_timeout: float,
        ) -> None: ...

    class AsyncClient(BaseClient):
        homeserver: str
        key_verifications: dict[str, Sas]

        @property
        def users_for_key_query(self) -> set[str]: ...
        async def discovery_info(self) -> DiscoveryInfoResponse | ErrorResponse: ...
        async def login_info(self) -> LoginInfoResponse | ErrorResponse: ...
        async def login(
            self, password: str, device_name: str = "",
        ) -> LoginResponse | ErrorResponse: ...
        async def start_key_verification(
            self, device: Device,
        ) -> ToDeviceResponse | ErrorResponse: ...
        async def accept_key_verification(
            self, transaction_id: str,
        ) -> ToDeviceResponse | ErrorResponse: ...
        async def confirm_short_auth_string(
            self, transaction_id: str,
        ) -> ToDeviceResponse | ErrorResponse: ...
        async def cancel_key_verification(
            self, transaction_id: str, reject: bool = False,
        ) -> ToDeviceResponse | ErrorResponse: ...
        async def to_device(
            self, message: ToDeviceMessage, tx_id: str | None = None,
        ) -> ToDeviceResponse | ErrorResponse: ...
        async def send_to_device_messages(self) -> list[ToDeviceResponse | ErrorResponse]: ...

    class MatrixPeer(BasePeer):
        client: AsyncClient

    def matrix_peer(
        server: MatrixServer, identity: MatrixIdentity, store_path: Path,
    ) -> AbstractAsyncContextManager[MatrixPeer]: ...
else:
    from nio import (
        AsyncClient,
        AsyncClientConfig,
        DiscoveryInfoResponse,
        KeyVerificationStart,
        LoginInfoResponse,
        LoginResponse,
        ToDeviceMessage,
        ToDeviceResponse,
        UnknownToDeviceEvent,
    )

    from tests.manual.matrix_peer import matrix_peer

__all__ = [
    "DiscoveryInfoResponse", "KeyVerificationStart", "LoginInfoResponse", "LoginResponse",
    "ToDeviceMessage", "ToDeviceResponse", "UnknownToDeviceEvent", "login_client", "matrix_peer",
]


@asynccontextmanager
async def login_client(
    server: MatrixServer, user_id: str, device_id: str = "",
) -> AsyncIterator[AsyncClient]:
    client = AsyncClient(
        server.url, user=user_id, device_id=device_id, store_path="",
        ssl=server.client_ssl_context,
        config=AsyncClientConfig(encryption_enabled=False, max_limit_exceeded=0,
                                 max_timeouts=0, request_timeout=2),
    )
    try:
        yield client
    finally:
        await client.close()
