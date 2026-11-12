import asyncio
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Final, Literal

from tests.manual.matrix_wire import DeviceKeys, OneTimeKey, WireEvent

type RequestKind = Literal[
    "whoami", "sync", "joined_members", "encryption", "upload", "query", "claim",
    "to_device", "room_send", "plaintext_room", "unknown",
]
ROOM_ID: Final = "!loopback:fixture.invalid"


@dataclass(frozen=True, slots=True)
class MatrixIdentity:
    user_id: str
    device_id: str
    access_token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class MatrixFault:
    status: int = 200
    disconnect: bool = False
    hold: bool = False
    entered: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    release: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    finished: asyncio.Event = field(default_factory=asyncio.Event, repr=False)


@dataclass(frozen=True, slots=True)
class WireRecord:
    kind: RequestKind
    transaction: str | None = None


@dataclass(frozen=True, slots=True)
class QueuedEvent:
    sequence: int
    event: WireEvent = field(repr=False)
    recipient: tuple[str, str] | None = None


class MatrixState:
    """Mutable, instance-local synthetic state; capacity exhaustion rejects new writes."""

    def __init__(self, limit: int = 100) -> None:
        if not 1 <= limit <= 100:
            raise AssertionError("Matrix fixture limit must be between 1 and 100")
        self.limit = limit
        self.room_id = ROOM_ID
        self.encrypted = True
        self.encryption_algorithm = "m.megolm.v1.aes-sha2"
        self.members: dict[str, str] = {}
        self.identities: dict[str, MatrixIdentity] = {}
        self.device_keys: dict[tuple[str, str], DeviceKeys] = {}
        self.one_time_keys: dict[tuple[str, str], dict[str, OneTimeKey]] = {}
        self.hidden_devices: set[tuple[str, str]] = set()
        self.faults: dict[RequestKind, MatrixFault] = {}
        self.records: deque[WireRecord] = deque(maxlen=limit)
        self.timeline: list[QueuedEvent] = []
        self.to_device: list[QueuedEvent] = []
        self.transactions: dict[tuple[str, str, str, str], str] = {}
        self.sequence = 0
        self.request_count = 0
        self.active_handlers = 0
        self.closed = False

    def advance(self) -> int:
        self.sequence += 1
        return self.sequence

    def provision(self, localpart: str, device_id: str) -> MatrixIdentity:
        for value in (localpart, device_id):
            if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value) is None:
                raise AssertionError("Use short synthetic Matrix identifiers")
        token = f"fixture:{localpart}:{device_id}"
        if token in self.identities:
            return self.identities[token]
        if len(self.identities) >= 16:
            raise AssertionError("Matrix fixture device capacity exhausted")
        identity = MatrixIdentity(f"@{localpart}:fixture.invalid", device_id, token)
        self.identities[token] = identity
        self.members[identity.user_id] = "join"
        return identity

    @property
    def timeline_count(self) -> int:
        return len(self.timeline)

    def state_events(self) -> list[WireEvent]:
        events = [WireEvent(
            type="m.room.member", sender=user_id, state_key=user_id,
            event_id=f"$member-{index}", origin_server_ts=0, content={"membership": membership},
        ) for index, (user_id, membership) in enumerate(self.members.items())]
        if self.encrypted:
            events.append(WireEvent(
                type="m.room.encryption", sender=next(iter(self.members)), state_key="",
                event_id="$encryption", origin_server_ts=0,
                content={"algorithm": self.encryption_algorithm},
            ))
        return events
