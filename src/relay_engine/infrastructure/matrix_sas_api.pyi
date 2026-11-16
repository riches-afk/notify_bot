from collections.abc import Callable
from datetime import datetime, timedelta
from enum import Enum

from pydantic import JsonValue
from vodozemac import EstablishedSas

from relay_engine.infrastructure.matrix_api import AsyncClient, ErrorResponse, Olm, ToDeviceResponse
from relay_engine.infrastructure.matrix_api import SyncResponse as BaseSyncResponse
from relay_engine.infrastructure.matrix_api import ToDeviceMessage as BaseToDeviceMessage
from relay_engine.infrastructure.matrix_store_api import MatrixStore, OlmDevice

class LocalProtocolError(Exception): ...
class StoreIntegrityError(Exception): ...

class ToDeviceMessage(BaseToDeviceMessage):
    type: str
    recipient: str
    recipient_device: str
    content: dict[str, JsonValue]

class ToDeviceEvent:
    sender: str
    source: dict[str, JsonValue]
    @classmethod
    def parse_event(cls, event_dict: dict[str, JsonValue]) -> ToDeviceEvent | None: ...

class KeyVerificationEvent(ToDeviceEvent):
    transaction_id: str

class KeyVerificationStart(KeyVerificationEvent):
    from_device: str

class KeyVerificationAccept(KeyVerificationEvent): ...
class KeyVerificationKey(KeyVerificationEvent): ...
class KeyVerificationMac(KeyVerificationEvent):
    mac: dict[str, str]
    keys: str
class KeyVerificationCancel(KeyVerificationEvent):
    code: str

class SasState(Enum):
    created = 0
    started = 1
    accepted = 2
    key_received = 3
    mac_received = 4
    canceled = 5

class Sas:
    own_user: str
    own_device: str
    own_fp_key: str
    other_olm_device: OlmDevice
    transaction_id: str
    state: SasState
    we_started_it: bool
    commitment: str | None
    chosen_mac_method: str
    chosen_key_agreement: str | None
    sas_accepted: bool
    cancel_code: str
    short_auth_string: list[str]
    verified_devices: list[str]
    established_sas: EstablishedSas | None
    creation_time: datetime
    _last_event_time: datetime
    _max_age: timedelta
    _max_event_timeout: timedelta
    def __init__(
        self, own_user: str, own_device: str, own_fp_key: str, other_olm_device: OlmDevice,
        transaction_id: str | None = ...,
    ) -> None: ...
    @classmethod
    def from_key_verification_start(
        cls, own_user: str, own_device: str, own_fp_key: str,
        other_olm_device: OlmDevice, event: KeyVerificationStart,
    ) -> Sas: ...
    @property
    def verified(self) -> bool: ...
    @property
    def canceled(self) -> bool: ...
    @property
    def timed_out(self) -> bool: ...
    def start_verification(self) -> ToDeviceMessage: ...
    def accept_verification(self) -> ToDeviceMessage: ...
    def share_key(self) -> ToDeviceMessage: ...
    def receive_accept_event(self, event: KeyVerificationAccept) -> None: ...
    def receive_key_event(self, event: KeyVerificationKey) -> None: ...
    def receive_mac_event(self, event: KeyVerificationMac) -> None: ...
    def accept_sas(self) -> None: ...
    def reject_sas(self) -> None: ...
    def cancel(self) -> None: ...
    def get_mac(self) -> ToDeviceMessage: ...
    def get_cancellation(self) -> ToDeviceMessage: ...
    def get_emoji(self) -> list[tuple[str, str]]: ...

class SyncResponse(BaseSyncResponse):
    to_device_events: list[ToDeviceEvent]
    @classmethod
    def from_dict(cls, parsed_dict: dict[str, JsonValue]) -> SyncResponse: ...

class SasOlm(Olm):
    store: MatrixStore
    user_id: str
    device_id: str
    outgoing_to_device_messages: list[ToDeviceMessage]

class SasClient(AsyncClient):
    homeserver: str
    olm: SasOlm | None
    @property
    def key_verifications(self) -> dict[str, Sas]: ...
    def create_key_verification(self, device: OlmDevice) -> ToDeviceMessage: ...
    def confirm_key_verification(self, transaction_id: str) -> ToDeviceMessage: ...
    async def confirm_short_auth_string(
        self, transaction_id: str, tx_id: str | None = ...,
    ) -> ToDeviceResponse | ErrorResponse: ...
    def _handle_decrypt_to_device(self, to_device_event: ToDeviceEvent) -> ToDeviceEvent | None: ...
    async def _handle_sync(self, response: SyncResponse) -> None: ...
    async def _on_expired_verifications(self, event: ToDeviceEvent) -> None: ...
    def add_to_device_callback(
        self, callback: Callable[[ToDeviceEvent], None],
        filter: type[ToDeviceEvent] | tuple[type[ToDeviceEvent], ...],
    ) -> None: ...
