from collections import deque
from dataclasses import dataclass, field
from typing import Final, Literal

from aiohttp import web
from pydantic import ConfigDict, Field, JsonValue, TypeAdapter

from tests.manual.matrix_events import MatrixEvents
from tests.manual.matrix_state import MatrixIdentity, MatrixState, QueuedEvent
from tests.manual.matrix_wire import WireEvent, WireModel, matrix_error

type PublicKind = Literal["discovery", "login_info", "login"]
type OnboardingKind = PublicKind | Literal["verification"]
type VerificationType = Literal[
    "m.key.verification.start", "m.key.verification.accept", "m.key.verification.key",
    "m.key.verification.mac", "m.key.verification.cancel", "m.key.verification.request",
    "m.key.verification.ready", "m.key.verification.done",
]
VERIFICATION_TYPE: Final = TypeAdapter(VerificationType)
VERIFICATION_TYPES: Final = frozenset({
    "m.key.verification.start", "m.key.verification.accept", "m.key.verification.key",
    "m.key.verification.mac", "m.key.verification.cancel", "m.key.verification.request",
    "m.key.verification.ready", "m.key.verification.done",
})


@dataclass(frozen=True, slots=True)
class SyntheticAccount:
    user_id: str
    password: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class OnboardingRecord:
    kind: OnboardingKind


@dataclass(frozen=True, slots=True)
class VerificationRecord:
    event_type: VerificationType
    sender: tuple[str, str]
    recipient: tuple[str, str]
    transaction_id: str


class LoginIdentifier(WireModel):
    model_config = ConfigDict(strict=True)
    type: Literal["m.id.user"]
    user: str = Field(min_length=1, max_length=255)


class PasswordLogin(WireModel):
    model_config = ConfigDict(strict=True)
    type: Literal["m.login.password"]
    identifier: LoginIdentifier
    password: str = Field(repr=False, min_length=1, max_length=255)
    device_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    initial_device_display_name: str | None = Field(default=None, max_length=100)


class VerificationContent(WireModel):
    model_config = ConfigDict(strict=True, extra="allow")
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)
    transaction_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    from_device: str | None = None


class VerificationSend(WireModel):
    messages: dict[str, dict[str, VerificationContent]] = Field(min_length=1, max_length=16)


class VerificationRelay:
    def __init__(self, state: MatrixState) -> None:
        self.state = state
        self.records: deque[VerificationRecord] = deque(maxlen=state.limit)

    async def send(self, request: web.Request, identity: MatrixIdentity) -> web.Response:
        payload = VerificationSend.model_validate_json(await request.read())
        event_type = VERIFICATION_TYPE.validate_python(request.match_info["event_type"])
        transaction = request.match_info["transaction"]
        MatrixEvents._transaction(transaction)
        key = (identity.user_id, identity.device_id, request.path.rsplit("/", 1)[0], transaction)
        if key in self.state.transactions:
            return web.json_response({})
        events = [(user, device, content) for user, devices in payload.messages.items()
                  for device, content in devices.items()]
        known = {(item.user_id, item.device_id) for item in self.state.identities.values()}
        if any((user, device) not in known for user, device, _ in events):
            return matrix_error(404, "M_NOT_FOUND")
        if any(content.from_device is not None and content.from_device != identity.device_id
               for _, _, content in events):
            return matrix_error(403, "M_FORBIDDEN")
        if (len(self.state.to_device) + len(events) > self.state.limit
                or len(self.state.transactions) >= self.state.limit * 2):
            return matrix_error(507, "M_RESOURCE_LIMIT_EXCEEDED")
        for user, device, content in events:
            self.state.to_device.append(QueuedEvent(
                self.state.advance(), WireEvent(type=event_type, sender=identity.user_id,
                                               content=content.model_dump(exclude_none=True)),
                (user, device),
            ))
            self.records.append(VerificationRecord(
                event_type, (identity.user_id, identity.device_id),
                (user, device), content.transaction_id,
            ))
        self.state.transactions[key] = ""
        return web.json_response({})
