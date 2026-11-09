import json
from dataclasses import dataclass
from typing import Literal

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue

type FeedKind = Literal["http", "ws"]


@dataclass(frozen=True, slots=True)
class EventPlan:
    total: int = 5000
    padding_bytes: int = 0

    def __post_init__(self) -> None:
        if type(self.total) is not int or not 0 <= self.total <= 5000:
            raise ValueConstraintError("fixture total must be an integer in 0..5000")
        if type(self.padding_bytes) is not int or not 0 <= self.padding_bytes <= 768:
            raise ValueConstraintError("fixture padding must be an integer in 0..768")

    def record(self, kind: FeedKind, index: int) -> dict[str, JsonValue]:
        if not 0 <= index < self.total:
            raise ValueConstraintError("fixture index must be inside the plan")
        receipt = f"{kind}-{index:05d}"
        body: dict[str, JsonValue] = {"receipt": receipt}
        if self.padding_bytes:
            body["padding"] = "x" * self.padding_bytes
        return {"id": receipt, "body": body}

    def frame(self, index: int) -> str:
        return json.dumps(self.record("ws", index), separators=(",", ":"))
