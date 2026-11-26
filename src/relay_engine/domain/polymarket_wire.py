from decimal import Decimal
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    Json,
    RootModel,
    field_validator,
    model_validator,
)

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue

type PolymarketPrice = Annotated[
    Decimal, Field(ge=0, le=1, allow_inf_nan=False, strict=False),
]


class _WireModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)


class PolymarketCore(_WireModel):
    id: str = Field(min_length=1, pattern=r"^\S+$")
    title: str | None = None

    @field_validator("title")
    @classmethod
    def require_available_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueConstraintError("Polymarket title must not be blank")
        return value


class PolymarketCorePage(RootModel[list[PolymarketCore]]):
    model_config = ConfigDict(frozen=True, strict=True)
    root: list[PolymarketCore] = Field(max_length=10)

    @field_validator("root")
    @classmethod
    def require_unique_ids(cls, value: list[PolymarketCore]) -> list[PolymarketCore]:
        if len({event.id for event in value}) != len(value):
            raise ValueConstraintError("Polymarket event IDs must be unique")
        return value


class RawPolymarketPage(RootModel[list[dict[str, JsonValue]]]):
    model_config = ConfigDict(frozen=True, strict=True)


class PolymarketMarket(_WireModel):
    id: str | None = None
    active: bool | None = None
    closed: bool | None = None
    archived: bool | None = None
    accepting_orders: bool | None = Field(default=None, alias="acceptingOrders")
    question: str | None = None
    description: str | None = None
    sports_market_type: str | None = Field(default=None, alias="sportsMarketType")
    group_item_title: str | None = Field(default=None, alias="groupItemTitle")
    group_item_threshold: str | None = Field(default=None, alias="groupItemThreshold")
    neg_risk: bool | None = Field(default=None, alias="negRisk")
    neg_risk_market_id: str | None = Field(default=None, alias="negRiskMarketID")
    outcomes: Json[list[Annotated[str, Field(min_length=1, pattern=r"\S")]]] | None = None
    outcome_prices: Json[list[PolymarketPrice | None]] | None = Field(
        default=None, alias="outcomePrices",
    )

    @model_validator(mode="after")
    def require_matching_outcomes(self) -> "PolymarketMarket":
        if (self.outcomes is not None and self.outcome_prices is not None
                and len(self.outcomes) != len(self.outcome_prices)):
            raise ValueConstraintError("Polymarket outcome labels and prices must match in length")
        return self


class PolymarketSport(_WireModel):
    sport: str | None = None


class PolymarketOptional(_WireModel):
    slug: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]+$")
    volume_24hr: float | None = Field(default=None, alias="volume24hr", ge=0, allow_inf_nan=False)
    description: str | None = None
    active: bool | None = None
    closed: bool | None = None
    archived: bool | None = None
    sport: PolymarketSport | None = None
    election_type: str | None = Field(default=None, alias="electionType")
    neg_risk: bool | None = Field(default=None, alias="negRisk")
    neg_risk_market_id: str | None = Field(default=None, alias="negRiskMarketID")
    markets: list[PolymarketMarket] | None = None


class PolymarketHeader(_WireModel):
    slug: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]+$")
    volume_24hr: float | None = Field(default=None, alias="volume24hr", ge=0, allow_inf_nan=False)
    description: str | None = None
    active: bool | None = None
    closed: bool | None = None
    archived: bool | None = None
    neg_risk: bool | None = Field(default=None, alias="negRisk")
    neg_risk_market_id: str | None = Field(default=None, alias="negRiskMarketID")


class PolymarketStructure(_WireModel):
    question: str | None = None
    description: str | None = None
    group_item_title: str | None = Field(default=None, alias="groupItemTitle")
    neg_risk: bool | None = Field(default=None, alias="negRisk")
    neg_risk_market_id: str | None = Field(default=None, alias="negRiskMarketID")


class PolymarketStatus(_WireModel):
    active: bool | None = None
    closed: bool | None = None
    archived: bool | None = None
    accepting_orders: bool | None = Field(default=None, alias="acceptingOrders")
