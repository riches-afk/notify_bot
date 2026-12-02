from decimal import Decimal
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationInfo,
    field_validator,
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
    root: list[PolymarketCore] = Field(max_length=100)

    @field_validator("root")
    @classmethod
    def require_valid_page(
        cls, value: list[PolymarketCore], info: ValidationInfo,
    ) -> list[PolymarketCore]:
        if isinstance(info.context, int) and len(value) > info.context:
            raise ValueConstraintError("Polymarket page exceeds requested event count")
        if len({event.id for event in value}) != len(value):
            raise ValueConstraintError("Polymarket event IDs must be unique")
        return value


class RawPolymarketPage(RootModel[list[dict[str, JsonValue]]]):
    model_config = ConfigDict(frozen=True, strict=True)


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
