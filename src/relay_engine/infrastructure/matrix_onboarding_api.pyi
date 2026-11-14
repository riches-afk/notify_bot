from relay_engine.infrastructure.matrix_api import AsyncClient as EngineAsyncClient
from relay_engine.infrastructure.matrix_api import (
    ErrorResponse,
    Response,
    ToDeviceMessage,
    ToDeviceResponse,
)

class DiscoveryInfoResponse(Response):
    homeserver_url: str
    identity_server_url: str | None

class LoginInfoResponse(Response):
    flows: list[str]

class LoginResponse(Response):
    user_id: str
    device_id: str
    access_token: str

class AsyncClient(EngineAsyncClient):
    user: str
    homeserver: str
    async def discovery_info(self) -> DiscoveryInfoResponse | ErrorResponse: ...
    async def login_info(self) -> LoginInfoResponse | ErrorResponse: ...
    async def login(
        self, password: str | None = ..., device_name: str | None = ..., token: str | None = ...,
    ) -> LoginResponse | ErrorResponse: ...
    async def to_device(
        self, message: ToDeviceMessage, tx_id: str | None = ...,
    ) -> ToDeviceResponse | ErrorResponse: ...
    async def accept_key_verification(
        self, transaction_id: str, tx_id: str | None = ...,
    ) -> ToDeviceResponse | ErrorResponse: ...
    async def confirm_short_auth_string(
        self, transaction_id: str, tx_id: str | None = ...,
    ) -> ToDeviceResponse | ErrorResponse: ...
    async def cancel_key_verification(
        self, transaction_id: str, reject: bool = ..., tx_id: str | None = ...,
    ) -> ToDeviceResponse | ErrorResponse: ...
