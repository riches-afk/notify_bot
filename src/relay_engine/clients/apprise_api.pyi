from enum import StrEnum

class NotifyFormat(StrEnum):
    TEXT = "text"

class PersistentStoreMode(StrEnum):
    MEMORY = "memory"

class AppriseImproperlyConfigured(Exception):
    def __init__(self, message: str, error_code: int = ...) -> None: ...

class AppriseAsset:
    async_mode: bool
    default_service_retry: int
    storage_mode: PersistentStoreMode
    def __init__(
        self, *, storage_mode: PersistentStoreMode, async_mode: bool,
        default_service_retry: int, service_timeout: float,
        result_log_memory_size: int, result_log_disk_size: int,
    ) -> None: ...

class NotifyBase:
    retry: int
    enabled: bool
    socket_connect_timeout: float
    socket_read_timeout: float
    asset: AppriseAsset
    @property
    def request_timeout(self) -> tuple[float, float]: ...
    def __len__(self) -> int: ...
    def notify(self, *, body: str, title: str, body_format: NotifyFormat) -> bool: ...
    async def async_notify(self, *, body: str, title: str, body_format: NotifyFormat) -> bool: ...

class Apprise:
    def __init__(self, *, asset: AppriseAsset) -> None: ...
    @staticmethod
    def instantiate(
        url: str, *, asset: AppriseAsset | None = ..., suppress_exceptions: bool = ...,
    ) -> NotifyBase | None: ...
    def add(self, services: NotifyBase) -> bool: ...
    def __len__(self) -> int: ...
    def __getitem__(self, index: int) -> NotifyBase: ...
