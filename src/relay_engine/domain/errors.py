from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, Literal

from relay_engine.domain.delivery_errors import DeliveryErrorCode, delivery_error_category

if TYPE_CHECKING:
    from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic


@dataclass(slots=True)
class ConfigurationError(Exception):
    path: str
    reason: str
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)

    def __str__(self) -> str:
        return f"invalid configuration at {self.path}: {self.reason}"


@dataclass(slots=True)
class ValueConstraintError(ValueError):
    reason: str
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)

    def __str__(self) -> str:
        return self.reason


type SendErrorCategory = Literal["transient", "rate_limited", "permanent", "unknown"]


@dataclass(slots=True, init=False)
class SendError(Exception):
    category: SendErrorCategory
    retry_after_seconds: float | None
    code: DeliveryErrorCode

    def __init__(
        self, category: SendErrorCategory, retry_after_seconds: float | None = None,
        *, code: DeliveryErrorCode | None = None,
    ) -> None:
        defaults: dict[SendErrorCategory, DeliveryErrorCode] = {
            "transient": "send_transient", "rate_limited": "send_rate_limited",
            "permanent": "send_permanent", "unknown": "send_unknown",
        }
        self.category = category
        self.code = defaults[category] if code is None else code
        if delivery_error_category(self.code) != category:
            raise ValueConstraintError("delivery error code is incompatible with its category")
        if retry_after_seconds is not None and (
            not isfinite(retry_after_seconds) or retry_after_seconds < 0
        ):
            raise ValueConstraintError("delivery Retry-After must be finite and nonnegative")
        self.retry_after_seconds = retry_after_seconds
        Exception.__init__(self, category, retry_after_seconds)

    def __str__(self) -> str:
        return f"delivery failed: {self.category}"
