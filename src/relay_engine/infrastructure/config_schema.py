import re
from typing import Annotated, Final, Literal, assert_never

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.llm_schema import LlmConfig
from relay_engine.infrastructure.proxy_endpoint import parse_proxy_endpoint

ENV_REFERENCE: Final = re.compile(r"^\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}$")
SECRET_VARIABLE: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EngineConfig(StrictModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    timezone: Literal["UTC"] = "UTC"
    shutdown_grace_seconds: int = Field(default=30, gt=0)
    max_event_bytes: int = Field(default=262144, gt=0, le=262144)
    max_batch_events: int = Field(default=100, gt=0, le=100)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_file: str | None = None

    @field_validator("log_file")
    @classmethod
    def require_log_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueConstraintError("a nonblank log file path without NUL is required")
        return value

    @model_serializer(mode="wrap")
    def serialize_log_file(self, handler: SerializerFunctionWrapHandler) -> dict[str, JsonValue]:
        serialized: dict[str, JsonValue] = handler(self)
        if self.log_file is None:
            serialized.pop("log_file", None)
        return serialized


class StorageConfig(StrictModel):
    sqlite_path: str = "./data/relay.db"
    busy_timeout_ms: int = Field(default=5000, gt=0)
    retention_days: int = Field(default=30, gt=0)


class TargetLimitConfig(StrictModel):
    max_concurrency: int = Field(default=1, gt=0)
    rate_per_second: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class WorkerConfig(StrictModel):
    routing_concurrency: Literal[1] = 1
    routing_scan_interval_seconds: int = Field(default=1, gt=0)
    dispatch_concurrency: int = Field(default=4, gt=0)
    dispatch_scan_interval_seconds: int = Field(default=1, gt=0)
    delivery_lease_seconds: int = Field(default=120, gt=0)
    delivery_client_rate_limits: dict[str, Annotated[float, Field(gt=0, allow_inf_nan=False)]] = (
        Field(default_factory=dict)
    )
    delivery_target_limits: dict[str, TargetLimitConfig] = Field(default_factory=dict)
    backlog_soft_limit: int = Field(default=10_000, gt=0)
    backlog_hard_limit: int = Field(default=50_000, gt=0)

    @model_validator(mode="after")
    def enforce_backlog_order(self) -> "WorkerConfig":
        if self.backlog_hard_limit < self.backlog_soft_limit:
            raise ValueConstraintError("backlog_hard_limit must be at least backlog_soft_limit")
        return self


class RetryConfig(StrictModel):
    routing_max_attempts: int = Field(default=3, gt=0)
    delivery_max_attempts: int = Field(default=6, gt=0)
    base_delay_seconds: int = Field(default=2, gt=0)
    max_delay_seconds: int = Field(default=3600, gt=0)

    @model_validator(mode="after")
    def enforce_delay_order(self) -> "RetryConfig":
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueConstraintError("max_delay_seconds must be at least base_delay_seconds")
        return self


class DedupConfig(StrictModel):
    mode: Literal["external_id", "content_window"] = "external_id"
    window_seconds: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def require_window_for_content_hash(self) -> "DedupConfig":
        if self.mode == "content_window" and self.window_seconds is None:
            raise ValueConstraintError("window_seconds is required for content_window dedup")
        if self.mode == "external_id" and self.window_seconds is not None:
            raise ValueConstraintError("window_seconds applies only to content_window dedup")
        return self


class SourceConfig(StrictModel):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    plugin: str = Field(min_length=1)
    enabled: bool = True
    interval_seconds: int = Field(default=60, gt=0)
    timeout_seconds: int = Field(default=15, gt=0)
    dedup: DedupConfig = Field(default_factory=DedupConfig)
    options: dict[str, JsonValue] = Field(default_factory=dict)


class ClientConfig(StrictModel):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    plugin: str = Field(min_length=1)
    enabled: bool = True
    options: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_managed_matrix_identity(self) -> "ClientConfig":
        if self.plugin == "matrix_e2ee":
            parse_matrix_client_id(self.id)
            if "crypto_store_path" in self.options:
                raise ValueConstraintError("managed Matrix options forbid crypto_store_path")
        return self


class TargetConfig(StrictModel):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    client_id: str = Field(min_length=1)
    destination: dict[str, str]

    @field_validator("destination")
    @classmethod
    def restrict_destination_fields(cls, value: dict[str, str]) -> dict[str, str]:
        if tuple(value) != ("url_env",):
            raise ValueConstraintError("destination must contain only url_env")
        if SECRET_VARIABLE.fullmatch(value["url_env"]) is None:
            raise ValueConstraintError("url_env must be an environment variable name")
        return value

class JsonFieldCondition(StrictModel):
    path: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
    operator: Literal["equals", "in", "exists"]
    values: tuple[JsonValue, ...] | None = None
    value: JsonValue = None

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
    def require_operand(self) -> "JsonFieldCondition":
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


class RouteCondition(StrictModel):
    content_kind: Literal["text", "json"] | None = None
    json_field: JsonFieldCondition | None = None


class ProcessorConfig(StrictModel):
    plugin: str = Field(min_length=1)
    options: dict[str, JsonValue] = Field(default_factory=dict)


class RouteConfig(StrictModel):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    enabled: bool = True
    source_ids: tuple[str, ...] = Field(min_length=1)
    when: RouteCondition = Field(default_factory=RouteCondition)
    processors: tuple[ProcessorConfig, ...] = ()
    target_ids: tuple[str, ...] = Field(min_length=1)


class ProxyConfig(StrictModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = False
    url: str = Field(repr=False)
    username_env: str | None = Field(default=None, pattern=SECRET_VARIABLE.pattern)
    password_env: str | None = Field(default=None, pattern=SECRET_VARIABLE.pattern)

    @field_validator("url")
    @classmethod
    def require_socks5_endpoint(cls, value: str) -> str:
        parse_proxy_endpoint(value)
        return value

    @model_validator(mode="after")
    def require_authentication_pair(self) -> "ProxyConfig":
        if (self.username_env is None) != (self.password_env is None):
            raise ValueConstraintError("username_env and password_env must be paired")
        return self


class NetworkConfig(StrictModel):
    proxy: ProxyConfig | None = None


class MatrixConfig(StrictModel):
    base_path: str = Field(default="runtime/matrix", strict=True)

    @field_validator("base_path")
    @classmethod
    def require_local_path(cls, value: str) -> str:
        if (
            not value.strip() or "\x00" in value or "://" in value
            or value.startswith(("//", "\\\\"))
        ):
            raise ValueConstraintError("Matrix base_path must be a nonempty local path")
        return value


class RelayConfig(StrictModel):
    schema_version: Literal[1]
    engine: EngineConfig = Field(default_factory=EngineConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    workers: WorkerConfig = Field(default_factory=WorkerConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    sources: tuple[SourceConfig, ...] = ()
    clients: tuple[ClientConfig, ...] = ()
    targets: tuple[TargetConfig, ...] = ()
    routes: tuple[RouteConfig, ...] = ()
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    llm: LlmConfig | None = None
    matrix: MatrixConfig | None = None

    @model_validator(mode="after")
    def require_matrix_root(self) -> "RelayConfig":
        if self.matrix is None and any(client.plugin == "matrix_e2ee" for client in self.clients):
            raise ValueConstraintError("matrix root configuration is required for Matrix clients")
        return self

    @model_serializer(mode="wrap")
    def serialize_llm(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        serialized: dict[str, object] = handler(self)
        if self.llm is None:
            serialized.pop("llm", None)
        if self.matrix is None:
            serialized.pop("matrix", None)
        return serialized
