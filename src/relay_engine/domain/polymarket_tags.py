from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, RootModel

from relay_engine.domain.models import JsonValue

type PolymarketTagId = Annotated[
    str, Field(strict=True, pattern=r"^[1-9][0-9]*$"),
]


class PolymarketTag(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    id: PolymarketTagId


class PolymarketTagCollection(RootModel[list[PolymarketTag] | None]):
    model_config = ConfigDict(frozen=True, strict=True)


def has_excluded_tag(
    tags: JsonValue,
    exclude_tag_ids: frozenset[str] = frozenset(),
) -> bool:
    if not exclude_tag_ids:
        return False
    collection = PolymarketTagCollection.model_validate(tags).root
    return any(tag.id in exclude_tag_ids for tag in collection or ())
