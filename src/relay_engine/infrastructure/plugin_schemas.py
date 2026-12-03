from typing import Final, Literal, assert_never
from urllib.parse import urlsplit

from pydantic import (
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from relay_engine.domain.client_options import AppriseOptions as AppriseOptions
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_options import MatrixOptions as MatrixOptions
from relay_engine.domain.polymarket_tags import PolymarketTagId
from relay_engine.domain.processor_options import CompactOptions as CompactOptions
from relay_engine.domain.processor_options import JsonFieldOptions as JsonFieldOptions
from relay_engine.domain.processor_options import JsonToTextOptions as JsonToTextOptions
from relay_engine.domain.processor_options import KeywordOptions as KeywordOptions
from relay_engine.domain.processor_options import PrefixOptions as PrefixOptions
from relay_engine.domain.processor_options import ReplaceOptions as ReplaceOptions
from relay_engine.infrastructure.config_schema import StrictModel
from relay_engine.infrastructure.polymarket_llm_config import PolymarketLlmSummaryOptions
from relay_engine.infrastructure.source_credentials import is_secret_header as is_secret_header
from relay_engine.infrastructure.source_credentials import (
    validate_source_headers,
    validate_source_query,
)

type Kind = Literal["text", "json"]
PATH_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"


class PolymarketTop10Options(StrictModel):
    debug: bool = Field(default=False, strict=True)
    top_n: int = Field(default=10, ge=10, le=100, strict=True)
    event_budget_bytes: int = Field(default=500, gt=0, strict=True)
    exclude_tag_ids: list[PolymarketTagId] = Field(default_factory=list, strict=True)
    llm_summary: PolymarketLlmSummaryOptions = Field(default_factory=PolymarketLlmSummaryOptions)

    @field_validator("exclude_tag_ids", mode="after")
    @classmethod
    def normalize_exclude_tag_ids(cls, value: list[PolymarketTagId]) -> list[PolymarketTagId]:
        return sorted(set(value), key=lambda identifier: (len(identifier), identifier))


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
    reconnect_max_seconds: int = Field(default=60, gt=0)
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
