from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from relay_engine.domain.llm import LlmErrorCode


class LlmDebugRecord(BaseModel):
    """An opt-in full diagnostic, redacted by its producer before publication."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    component: Literal["llm"] = "llm"
    level: Literal["DEBUG"] = "DEBUG"
    call_id: str
    node: str
    stage: Literal["call", "request", "response", "result"]
    timestamp_ms: int
    duration_ms: int
    attempt_no: int | None = None
    status_code: int | None = None
    method: str | None = None
    url: str | None = Field(default=None, repr=False)
    headers: tuple[tuple[str, str], ...] = Field(default=(), repr=False)
    body: str | None = Field(default=None, repr=False)
    body_encoding: Literal["utf-8", "latin-1"] | None = None
    body_complete: bool | None = None
    payload: JsonValue = Field(default=None, repr=False)
    outcome: Literal["succeeded", "failed", "timeout", "cancelled"] | None = None
    error_code: LlmErrorCode | None = None
    error_type: str | None = None
    error_message: str | None = Field(default=None, repr=False)
