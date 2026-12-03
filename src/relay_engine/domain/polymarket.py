import json
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from hashlib import sha256
from math import isfinite
from typing import assert_never

from pydantic import Field, ValidationError

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.models import (
    MAX_EVENT_BYTES,
    FrozenModel,
    SourceBatch,
    SourceEvent,
)
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket_rendering import (
    ChildTitleSlot,
    ParentTitleSlot,
    PolymarketRenderPlan,
    PreparedObservation,
)
from relay_engine.domain.polymarket_types import (
    GenericSummary,
    ParentDetails,
    ParseFailureSummary,
    PreparedPage,
    PreparedParent,
)


@dataclass(frozen=True, slots=True)
class PolymarketSettings:
    timeout_seconds: float = 15
    max_event_bytes: int = MAX_EVENT_BYTES
    max_decoded_response_bytes: int = 33_554_432
    proxy: Socks5Proxy | None = field(default=None, repr=False)
    debug: bool = False
    top_n: int = 10
    event_budget_bytes: int = 500
    total_text_budget: int = field(init=False)

    def __post_init__(self) -> None:
        if type(self.top_n) is not int or not 10 <= self.top_n <= 100:
            raise ValueConstraintError("Polymarket top_n must be an integer from 10 to 100")
        if type(self.event_budget_bytes) is not int or self.event_budget_bytes <= 0:
            raise ValueConstraintError("Polymarket event_budget_bytes must be a positive integer")
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("Polymarket timeout must be finite and positive")
        for value, maximum in ((self.max_event_bytes, MAX_EVENT_BYTES),
                               (self.max_decoded_response_bytes, 33_554_432)):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueConstraintError(
                    "Polymarket byte limit must be a positive supported integer",
                )
        object.__setattr__(self, "total_text_budget", self.event_budget_bytes * self.top_n)


class PolymarketCheckpoint(FrozenModel):
    version: int = Field(ge=1, le=1)
    last_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(gt=0)


def validate_polymarket_policy(interval_seconds: int) -> None:
    if type(interval_seconds) is not int or interval_seconds <= 0:
        raise ConfigurationError("sources.interval_seconds", "must be a positive integer")


def observation_batch(
    page: PreparedPage, baseline: PolymarketCheckpoint | None, max_event_bytes: int,
    *, debug: bool = False, tag_filter_enabled: bool = False, top_n: int = 10,
    max_text_bytes: int | None = None,
) -> SourceBatch:
    return prepare_observation(
        page, baseline, max_event_bytes, debug=debug, tag_filter_enabled=tag_filter_enabled,
        top_n=top_n, max_text_bytes=max_text_bytes,
    ).original_batch


def prepare_observation(
    page: PreparedPage, baseline: PolymarketCheckpoint | None, max_event_bytes: int,
    *, debug: bool = False, tag_filter_enabled: bool = False, top_n: int = 10,
    max_text_bytes: int | None = None,
) -> PreparedObservation:
    """Suppress unchanged IDs, admit original detail blocks once, then freeze visible slots."""
    ordered_ids = json.dumps([event.id for event in page.parents], ensure_ascii=False,
                             separators=(",", ":"))
    signature = sha256(ordered_ids.encode("utf-8")).hexdigest()
    if not debug and baseline is not None and baseline.last_signature == signature:
        return PreparedObservation(SourceBatch(events=()), None)
    revision = 1 if baseline is None else baseline.revision + 1
    identity = f"polymarket-top10:v1:{revision}:{signature}"
    parents = tuple(_title_slot(rank, item) for rank, item in enumerate(page.parents, 1))
    plan = PolymarketRenderPlan(
        f"Polymarket · TOP {top_n}", parents, max_event_bytes,
        max_text_bytes=(PolymarketSettings(top_n=top_n).total_text_budget
                        if max_text_bytes is None else max_text_bytes),
        empty_message=("No matching active events available." if tag_filter_enabled
                       else "No active events available."),
    )
    content = plan.render_content()
    if len(content.text.encode("utf-8")) > plan.max_text_bytes:
        raise SourceError("limit") from None
    try:
        event = SourceEvent(external_id=identity, content=content)
    except ValidationError:
        raise SourceError("limit") from None
    if len(event.model_dump_json().encode("utf-8")) > max_event_bytes:
        raise SourceError("limit")
    for position, item in enumerate(page.parents):
        parent = _with_details(plan.parents[position], item.details)
        if parent == plan.parents[position]:
            continue
        candidate = replace(plan, parents=(
            *plan.parents[:position], parent, *plan.parents[position + 1:],
        ))
        content = candidate.render_content()
        if len(content.text.encode("utf-8")) > plan.max_text_bytes:
            continue
        try:
            expanded = SourceEvent(external_id=identity, content=content)
        except ValidationError:
            continue
        if len(expanded.model_dump_json().encode("utf-8")) <= max_event_bytes:
            plan, event = candidate, expanded
    batch = SourceBatch(events=(event,), has_checkpoint=True, checkpoint={
        "version": 1, "last_signature": signature, "revision": revision,
    })
    return PreparedObservation(batch, plan if page.parents else None)


def format_probability(price: Decimal) -> str:
    return f"{price * 100:.2f}%"


def _title_slot(ordinal: int, parent: PreparedParent) -> ParentTitleSlot:
    match parent.details:
        case GenericSummary(kind=kind, slug=slug):
            return ParentTitleSlot(
                ordinal, parent.title, kind,
                url=None if slug is None else f"https://polymarket.com/event/{slug}",
            )
        case ParseFailureSummary():
            return ParentTitleSlot(ordinal, parent.title, None)
        case unreachable:
            assert_never(unreachable)


def _with_details(parent: ParentTitleSlot, details: ParentDetails) -> ParentTitleSlot:
    match details:
        case GenericSummary(markets=markets, volume_24hr=volume, total_markets=total):
            lines = []
            if volume is not None:
                lines.append(f"Vol：{_format_volume(volume)}")
            lines.append(f"Mkts：{len(markets)}/{total}")
            children = tuple(ChildTitleSlot(
                market.ordinal, market.heading, market.quote.label,
                format_probability(market.quote.price), market.show_outcome_label,
            ) for market in markets)
            return replace(parent, children=children, detail_lines=(" · ".join(lines),))
        case ParseFailureSummary():
            return parent
        case unreachable:
            assert_never(unreachable)


def _format_volume(volume: float) -> str:
    value = Decimal(str(volume))
    with localcontext() as context:
        context.prec = max(28, value.adjusted() + 3)
        unit = 0
        while value >= 1000 and unit < 3:
            value /= 1000
            unit += 1
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if rounded >= 1000 and unit < 3:
            rounded /= 1000
            unit += 1
        number = format(rounded, "f").rstrip("0").rstrip(".")
    return number + ("", "K", "M", "B")[unit]
