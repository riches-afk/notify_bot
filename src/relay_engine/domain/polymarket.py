import json
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite

from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError, field_validator

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.models import (
    MAX_EVENT_BYTES,
    FrozenModel,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError


@dataclass(frozen=True, slots=True)
class PolymarketSettings:
    timeout_seconds: float = 15
    max_event_bytes: int = MAX_EVENT_BYTES
    max_decoded_response_bytes: int = 33_554_432
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("Polymarket timeout must be finite and positive")
        for value, maximum in ((self.max_event_bytes, MAX_EVENT_BYTES),
                               (self.max_decoded_response_bytes, 33_554_432)):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueConstraintError(
                    "Polymarket byte limit must be a positive supported integer",
                )


class PolymarketEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    id: str = Field(min_length=1, pattern=r"^\S+$")
    title: str | None = None
    slug: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]+$")
    volume_24hr: float | None = Field(default=None, alias="volume24hr", ge=0, allow_inf_nan=False)

    @field_validator("title")
    @classmethod
    def require_available_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueConstraintError("Polymarket title must not be blank")
        return value


class PolymarketPage(RootModel[list[PolymarketEvent]]):
    model_config = ConfigDict(frozen=True, strict=True)
    root: list[PolymarketEvent] = Field(max_length=10)

    @field_validator("root")
    @classmethod
    def require_unique_ids(cls, value: list[PolymarketEvent]) -> list[PolymarketEvent]:
        if len({event.id for event in value}) != len(value):
            raise ValueConstraintError("Polymarket event IDs must be unique")
        return value


class PolymarketCheckpoint(FrozenModel):
    version: int = Field(ge=1, le=1)
    last_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(gt=0)


def validate_polymarket_policy(interval_seconds: int, dedup_mode: str) -> None:
    if interval_seconds != 3600:
        raise ConfigurationError("sources.interval_seconds", "polymarket_top10 requires 3600")
    if dedup_mode != "external_id":
        raise ConfigurationError("sources.dedup.mode", "polymarket_top10 requires external_id")


def observation_batch(
    page: PolymarketPage, baseline: PolymarketCheckpoint | None, max_event_bytes: int,
) -> SourceBatch:
    ordered_ids = json.dumps([event.id for event in page.root], ensure_ascii=False,
                             separators=(",", ":"))
    signature = sha256(ordered_ids.encode("utf-8")).hexdigest()
    if baseline is not None and baseline.last_signature == signature:
        return SourceBatch(events=())
    revision = 1 if baseline is None else baseline.revision + 1
    lines = ["Polymarket Top 10 by 24h volume"]
    if not page.root:
        lines.append("No active events available.")
    for rank, item in enumerate(page.root, 1):
        lines.append(f"{rank}. {item.title or f'Event {item.id}'}")
        if item.volume_24hr is not None:
            lines.append(f"24h volume: {item.volume_24hr:,.2f}")
        if item.slug is not None:
            lines.append(f"https://polymarket.com/event/{item.slug}")
    try:
        event = SourceEvent(
            external_id=f"polymarket-top10:v1:{revision}:{signature}",
            content=TextContent(text="\n".join(lines)),
        )
    except ValidationError:
        raise SourceError("limit") from None
    if len(event.model_dump_json().encode("utf-8")) > max_event_bytes:
        raise SourceError("limit")
    return SourceBatch(events=(event,), has_checkpoint=True, checkpoint={
        "version": 1, "last_signature": signature, "revision": revision,
    })
