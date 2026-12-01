from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from relay_engine.domain.errors import ValueConstraintError

type NodeName = Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")]


class _StrictLlmModel(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True,
    )


class LlmNodeConfig(_StrictLlmModel):
    base_url: str = Field(repr=False)
    api_key_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    model: str = Field(repr=False)
    timeout_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    request_timeout_seconds: float = Field(default=20, gt=0, allow_inf_nan=False)
    max_concurrency: int = Field(default=4, gt=0)
    max_retries: int = Field(default=2, ge=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    token_limit_parameter: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    temperature: float | None = Field(default=None, allow_inf_nan=False)

    @field_validator("base_url", "model")
    @classmethod
    def require_literal_unicode(cls, value: str) -> str:
        valid_unicode = True
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            valid_unicode = False
        if not valid_unicode or not value.strip() or "${" in value:
            raise ValueConstraintError("a nonblank Unicode value without interpolation is required")
        return value

    @field_validator("base_url")
    @classmethod
    def require_https_root(cls, value: str) -> str:
        if any(character.isspace() or ord(character) < 32 or 127 <= ord(character) <= 159
               for character in value) or "\\" in value:
            raise ValueConstraintError("a valid HTTPS API root is required")
        invalid_endpoint = False
        try:
            endpoint = urlsplit(value)
            host = endpoint.hostname
            port = endpoint.port
        except ValueError:
            invalid_endpoint = True
        if invalid_endpoint:
            raise ValueConstraintError("a valid HTTPS API root is required")
        if (
            endpoint.scheme != "https" or not host
            or (port is not None and not 1 <= port <= 65535)
            or endpoint.netloc.endswith(":") or "@" in endpoint.netloc
            or "?" in value or "#" in value
        ):
            raise ValueConstraintError("a valid HTTPS API root is required")
        return value


class LlmConfig(_StrictLlmModel):
    debug: bool = False
    default_node: NodeName
    nodes: dict[NodeName, LlmNodeConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def require_default_node(self) -> "LlmConfig":
        if self.default_node not in self.nodes:
            raise ValueConstraintError("default_node must reference a configured node")
        return self
