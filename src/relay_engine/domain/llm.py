from dataclasses import dataclass, field
from typing import Literal, assert_never

type LlmErrorCode = Literal[
    "invalid_request", "unknown_node", "service_closed", "authentication_failed",
    "permission_denied", "rate_limited", "provider_error", "request_rejected",
    "request_timeout", "connection_failed", "invalid_response", "total_timeout",
    "refused", "unsupported_response",
]


@dataclass(frozen=True, slots=True)
class LlmUsage:
    prompt_tokens: int | None = field(default=None, repr=False)
    completion_tokens: int | None = field(default=None, repr=False)
    total_tokens: int | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class LlmReply:
    text: str = field(repr=False)
    node: str
    finish_reason: Literal["stop", "length"]
    complete: bool
    model: str | None = field(default=None, repr=False)
    response_id: str | None = field(default=None, repr=False)
    usage: LlmUsage | None = field(default=None, repr=False)


@dataclass(slots=True)
class LlmError(Exception):
    """Remain mutable so context managers can restore exception tracebacks."""

    code: LlmErrorCode
    status_code: int | None = None

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)

    @property
    def message(self) -> str:
        match self.code:
            case "invalid_request":
                return "invalid LLM request"
            case "unknown_node":
                return "unknown LLM node"
            case "service_closed":
                return "LLM service is closed"
            case "authentication_failed":
                return "LLM authentication failed"
            case "permission_denied":
                return "LLM permission denied"
            case "rate_limited":
                return "LLM rate limit reached"
            case "provider_error":
                return "LLM provider failed"
            case "request_rejected":
                return "LLM request rejected"
            case "request_timeout":
                return "LLM request timed out"
            case "connection_failed":
                return "LLM connection failed"
            case "invalid_response":
                return "invalid LLM response"
            case "total_timeout":
                return "LLM total timeout exceeded"
            case "refused":
                return "LLM request refused"
            case "unsupported_response":
                return "unsupported LLM response"
            case unreachable:
                assert_never(unreachable)

    def __str__(self) -> str:
        return self.message
