import json
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from typing import assert_never

from pydantic import Field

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
from relay_engine.domain.polymarket_types import (
    GenericSummary,
    ParentDetails,
    ParseFailureSummary,
    PreparedPage,
)


@dataclass(frozen=True, slots=True)
class PolymarketSettings:
    timeout_seconds: float = 15
    max_event_bytes: int = MAX_EVENT_BYTES
    max_decoded_response_bytes: int = 33_554_432
    proxy: Socks5Proxy | None = field(default=None, repr=False)
    debug: bool = False

    def __post_init__(self) -> None:
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("Polymarket timeout must be finite and positive")
        for value, maximum in ((self.max_event_bytes, MAX_EVENT_BYTES),
                               (self.max_decoded_response_bytes, 33_554_432)):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueConstraintError(
                    "Polymarket byte limit must be a positive supported integer",
                )


class PolymarketCheckpoint(FrozenModel):
    version: int = Field(ge=1, le=1)
    last_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(gt=0)


def validate_polymarket_policy(interval_seconds: int) -> None:
    if type(interval_seconds) is not int or interval_seconds <= 0:
        raise ConfigurationError("sources.interval_seconds", "must be a positive integer")


def observation_batch(
    page: PreparedPage, baseline: PolymarketCheckpoint | None, max_event_bytes: int,
    *, debug: bool = False, tag_filter_enabled: bool = False,
) -> SourceBatch:
    ordered_ids = json.dumps([event.id for event in page.parents], ensure_ascii=False,
                             separators=(",", ":"))
    signature = sha256(ordered_ids.encode("utf-8")).hexdigest()
    if not debug and baseline is not None and baseline.last_signature == signature:
        return SourceBatch(events=())
    revision = 1 if baseline is None else baseline.revision + 1
    identity = f"polymarket-top10:v1:{revision}:{signature}"
    header = ("Polymarket Top 10 by 24h volume (excluding configured tags)"
              if tag_filter_enabled else "Polymarket Top 10 by 24h volume")
    blocks = [f"{rank}. {item.title}" for rank, item in enumerate(page.parents, 1)]
    if not page.parents:
        blocks.append("No matching active events available."
                      if tag_filter_enabled else "No active events available.")
    text = "\n".join([header, *blocks])
    if len(text.encode("utf-8")) > 6000:
        raise SourceError("limit") from None
    event = SourceEvent(external_id=identity, content=TextContent(text=text))
    if len(event.model_dump_json().encode("utf-8")) > max_event_bytes:
        raise SourceError("limit")
    for position, item in enumerate(page.parents):
        details = _optional_lines(item.details)
        if not details:
            continue
        candidate = blocks.copy()
        candidate[position] += "\n" + "\n".join(details)
        text = "\n".join([header, *candidate])
        if len(text.encode("utf-8")) > 6000:
            continue
        expanded = SourceEvent(external_id=identity, content=TextContent(text=text))
        if len(expanded.model_dump_json().encode("utf-8")) <= max_event_bytes:
            blocks, event = candidate, expanded
    return SourceBatch(events=(event,), has_checkpoint=True, checkpoint={
        "version": 1, "last_signature": signature, "revision": revision,
    })


def format_probability(price: Decimal) -> str:
    return f"{price * 100:.2f}%"


def _optional_lines(details: ParentDetails) -> tuple[str, ...]:
    match details:
        case GenericSummary(markets=()):
            return ()
        case GenericSummary(markets=markets, volume_24hr=volume, slug=slug, total_markets=total):
            lines = []
            if volume is not None:
                lines.append(f"24h volume: {volume:,.2f}")
            if slug is not None:
                lines.append(f"https://polymarket.com/event/{slug}")
            if len(markets) < total:
                lines.append(f"Markets shown: {len(markets)}/{total}")
            for market in markets:
                lines.append(f"{market.heading} (market-implied probabilities):")
                lines.append(f"  {market.quote.label}: {format_probability(market.quote.price)}")
            return tuple(lines)
        case ParseFailureSummary():
            return ()
        case unreachable:
            assert_never(unreachable)
