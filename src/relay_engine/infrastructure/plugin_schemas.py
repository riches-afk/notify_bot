import re
from string import Formatter
from typing import Final, Literal, assert_never
from urllib.parse import urlsplit

from pydantic import (
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.config_schema import StrictModel
from relay_engine.infrastructure.source_credentials import is_secret_header as is_secret_header
from relay_engine.infrastructure.source_credentials import (
    validate_source_headers,
    validate_source_query,
)

type Kind = Literal["text", "json"]
PATH_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"


class HttpOptions(StrictModel):
    url: str
    method: Literal["GET"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, str] = Field(default_factory=dict)
    items_path: str | None = Field(default=None, pattern=PATH_PATTERN)
    external_id_path: str | None = Field(default=None, pattern=PATH_PATTERN)
    occurred_at_path: str | None = Field(default=None, pattern=PATH_PATTERN)
    content_path: str = Field(pattern=PATH_PATTERN)
    content_kind: Kind
    cursor_query_param: str | None = Field(default=None, min_length=1)
    next_checkpoint_path: str | None = Field(default=None, pattern=PATH_PATTERN)

    @field_validator("url")
    @classmethod
    def require_https(cls, value: str) -> str:
        return _secure_url(value, "https")

    @field_validator("headers")
    @classmethod
    def restrict_authentication(cls, value: dict[str, str]) -> dict[str, str]:
        validate_source_headers(value)
        return value

    @field_validator("query_params")
    @classmethod
    def restrict_query_credentials(cls, value: dict[str, str]) -> dict[str, str]:
        validate_source_query(value)
        return value

    @model_validator(mode="after")
    def require_cursor_pair(self) -> "HttpOptions":
        if (self.cursor_query_param is None) != (self.next_checkpoint_path is None):
            raise ValueConstraintError("cursor_query_param and next_checkpoint_path must be paired")
        return self


class WebSocketOptions(StrictModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    subprotocols: tuple[str, ...] = ()
    subscription_json: JsonValue = None
    external_id_path: str | None = Field(default=None, pattern=PATH_PATTERN)
    content_path: str = Field(pattern=PATH_PATTERN)
    content_kind: Kind
    connect_timeout_seconds: int = Field(default=10, gt=0)
    heartbeat_seconds: int = Field(default=25, gt=0)
    reconnect_max_seconds: int = Field(default=60, gt=0, le=60)
    resume_supported: Literal[False] = False

    @field_validator("url")
    @classmethod
    def require_wss(cls, value: str) -> str:
        return _secure_url(value, "wss")

    @field_validator("headers")
    @classmethod
    def restrict_authentication(cls, value: dict[str, str]) -> dict[str, str]:
        validate_source_headers(value)
        return value

    @field_validator("subscription_json")
    @classmethod
    def reject_subscription_secret_references(cls, value: JsonValue) -> JsonValue:
        _reject_env_markers(value)
        return value


class AppriseOptions(StrictModel):
    timeout_seconds: int = Field(default=15, gt=0)
    internal_retries: Literal[0] = 0
    max_concurrency: int = Field(default=2, gt=0)


class JsonToTextOptions(StrictModel):
    template: str
    missing_field: Literal["reject"] = "reject"

    @field_validator("template")
    @classmethod
    def restrict_template_fields(cls, value: str) -> str:
        if "${" in value:
            raise ValueConstraintError("template cannot contain ENV references")
        try:
            fields = tuple(Formatter().parse(value))
        except ValueError:
            raise ValueConstraintError("invalid template braces") from None
        for _, field, format_spec, conversion in fields:
            if field is not None and (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) is None or format_spec or conversion
            ):
                raise ValueConstraintError("template accepts only simple named fields")
        return value


class KeywordOptions(StrictModel):
    keywords: tuple[str, ...] = Field(min_length=1)
    case_sensitive: bool = True
    exclude: bool = False


class JsonFieldOptions(StrictModel):
    path: str = Field(pattern=PATH_PATTERN)
    operator: Literal["equals", "in", "exists"]
    value: JsonValue = None
    values: tuple[JsonValue, ...] | None = None

    @model_serializer(mode="wrap")
    def serialize_operands(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, JsonValue | tuple[JsonValue, ...]]:
        serialized: dict[str, JsonValue | tuple[JsonValue, ...]] = handler(self)
        if "value" not in self.model_fields_set:
            serialized.pop("value", None)
        if self.values is None:
            serialized.pop("values", None)
        return serialized

    @model_validator(mode="after")
    def require_operator_operand(self) -> "JsonFieldOptions":
        match self.operator:
            case "in":
                if not self.values or "value" in self.model_fields_set:
                    raise ValueConstraintError("in requires nonempty values and no value")
            case "equals":
                if "value" not in self.model_fields_set or self.values is not None:
                    raise ValueConstraintError("equals requires value and no values")
            case "exists":
                if self.values is not None or "value" in self.model_fields_set:
                    raise ValueConstraintError("exists accepts no operand")
            case unreachable:
                assert_never(unreachable)
        return self


class ReplaceOptions(StrictModel):
    old: str = Field(min_length=1)
    new: str


class PrefixOptions(StrictModel):
    prefix: str


class CompactOptions(StrictModel):
    pass


def _secure_url(value: str, scheme: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueConstraintError("invalid URL") from None
    if (
        parsed.scheme != scheme
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.query
        or "${" in value
        or any(character.isspace() for character in value)
        or (port is not None and port < 1)
    ):
        raise ValueConstraintError(f"URL must use {scheme} without credentials, query or fragment")
    return value


def _reject_env_markers(value: JsonValue) -> None:
    match value:
        case dict():
            for child in value.values():
                _reject_env_markers(child)
        case list():
            for child in value:
                _reject_env_markers(child)
        case str() if "${ENV:" in value:
            raise ValueConstraintError("ENV references are not allowed in subscription payloads")
        case str() | int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)
