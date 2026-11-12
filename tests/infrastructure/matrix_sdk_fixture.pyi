from collections.abc import Callable

from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice

type StoreFactory = Callable[[str, str, str, str, str], GuardedMatrixStore]

class AsyncClientConfig:
    def __init__(
        self, *, store: StoreFactory, store_name: str, pickle_key: str,
        encryption_enabled: bool, store_sync_tokens: bool,
    ) -> None: ...

class DeviceStore:
    def __getitem__(self, user_id: str) -> dict[str, OlmDevice]: ...

class Olm:
    account: OlmAccount
    device_store: DeviceStore

class ClientSession: ...

class AsyncClient:
    store: GuardedMatrixStore | None
    olm: Olm | None
    client_session: ClientSession | None
    def __init__(
        self, homeserver: str, *, user: str, device_id: str, store_path: str,
        config: AsyncClientConfig,
    ) -> None: ...
    def restore_login(self, user_id: str, device_id: str, access_token: str) -> None: ...
    async def close(self) -> None: ...
