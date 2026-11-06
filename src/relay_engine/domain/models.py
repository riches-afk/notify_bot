import copy
import math
from datetime import UTC, datetime
from typing import Final, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from relay_engine.domain.errors import ValueConstraintError

MAX_EVENT_BYTES: Final = 262_144
MAX_BATCH_EVENTS: Final = 100
MAX_JSON_DEPTH: Final = 64

type ContentKind = Literal["text", "json"]
type JsonValue = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _validate_json(value: JsonValue, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueConstraintError("JSON nesting exceeds the maximum depth")
    match value:
        case dict():
            for child in value.values():
                _validate_json(child, depth + 1)
        case list():
            for child in value:
                _validate_json(child, depth + 1)
        case float() if not math.isfinite(value):
            raise ValueConstraintError("JSON numbers must be finite")
        case str() | int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)


def _owned_json(value: JsonValue) -> JsonValue:
    _validate_json(value)
    return copy.deepcopy(value)


def _owned_mapping(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    _validate_json(value)
    return copy.deepcopy(value)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueConstraintError("datetime must include a timezone")
    return value.astimezone(UTC)


class TextContent(FrozenModel):
    kind: Literal["text"] = "text"
    text: str


class JsonContent(FrozenModel):
    kind: Literal["json"] = "json"
    value: JsonValue

    @field_validator("value")
    @classmethod
    def own_json_value(cls, value: JsonValue) -> JsonValue:
        return _owned_json(value)


type Content = TextContent | JsonContent


def _owned_content(value: Content) -> Content:
    match value:
        case TextContent():
            return value
        case JsonContent(value=payload):
            return JsonContent(value=_owned_json(payload))
        case unreachable:
            assert_never(unreachable)


class SourceEvent(FrozenModel):
    external_id: str | None = None
    occurred_at: datetime | None = None
    content: Content = Field(discriminator="kind")
    attributes: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def require_aware_timestamp(cls, value: datetime | None) -> datetime | None:
        return _aware(value)

    @field_validator("content")
    @classmethod
    def own_content(cls, value: Content) -> Content:
        return _owned_content(value)

    @field_validator("attributes")
    @classmethod
    def own_attributes(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _owned_mapping(value)

    @model_validator(mode="after")
    def enforce_size_limit(self) -> "SourceEvent":
        if len(self.model_dump_json().encode("utf-8")) > MAX_EVENT_BYTES:
            raise ValueConstraintError("serialized event exceeds 256 KiB")
        return self


class SourceBatch(FrozenModel):
    events: tuple[SourceEvent, ...]
    has_checkpoint: bool = False
    checkpoint: JsonValue = None

    @field_validator("checkpoint")
    @classmethod
    def own_checkpoint(cls, value: JsonValue) -> JsonValue:
        return _owned_json(value)

    @model_validator(mode="after")
    def enforce_batch_limit(self) -> "SourceBatch":
        if len(self.events) > MAX_BATCH_EVENTS:
            raise ValueConstraintError("batch exceeds 100 events")
        if not self.has_checkpoint and self.checkpoint is not None:
            raise ValueConstraintError("checkpoint must be null when has_checkpoint is false")
        return self


class InboundMessage(FrozenModel):
    schema_version: Literal[1] = 1
    id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    dedup_key: str = Field(min_length=1)
    occurred_at: datetime | None
    received_at: datetime
    content: Content = Field(discriminator="kind")
    attributes: dict[str, JsonValue]
    route_config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("occurred_at", "received_at")
    @classmethod
    def require_aware_timestamps(cls, value: datetime | None) -> datetime | None:
        return _aware(value)

    @field_validator("content")
    @classmethod
    def own_content(cls, value: Content) -> Content:
        return _owned_content(value)

    @field_validator("attributes")
    @classmethod
    def own_attributes(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _owned_mapping(value)


class DeliveryIntent(FrozenModel):
    route_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    destination: dict[str, JsonValue]
    content: Content = Field(discriminator="kind")

    @field_validator("destination")
    @classmethod
    def own_destination(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _owned_mapping(value)

    @field_validator("content")
    @classmethod
    def own_content(cls, value: Content) -> Content:
        return _owned_content(value)


class DeliveryRequest(FrozenModel):
    delivery_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    route_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    destination: dict[str, JsonValue]
    content: Content = Field(discriminator="kind")

    @field_validator("destination")
    @classmethod
    def own_destination(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _owned_mapping(value)

    @field_validator("content")
    @classmethod
    def own_content(cls, value: Content) -> Content:
        return _owned_content(value)


class SendResult(FrozenModel):
    remote_message_id: str | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def own_metadata(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _owned_mapping(value)


class ClientCapabilities(FrozenModel):
    content_kinds: frozenset[ContentKind] = frozenset({"text", "json"})
    supports_reply: bool = False
