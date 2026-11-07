import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Final

from relay_engine.domain.errors import ValueConstraintError

_IDENTIFIER: Final = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True, slots=True)
class TargetDispatchLimit:
    max_concurrency: int = 1
    rate_per_second: float | None = None

    def __post_init__(self) -> None:
        _positive_integer(self.max_concurrency, "target max_concurrency")
        if self.rate_per_second is not None:
            _positive_rate(self.rate_per_second, "target rate_per_second")


@dataclass(frozen=True, slots=True)
class DispatchSettings:
    """Operational limits; rates use burst-one tokens and a caller-owned monotonic clock."""

    global_concurrency: int = 4
    lease_seconds: int = 120
    scan_interval_seconds: float = 1.0
    shutdown_grace_seconds: float = 30.0
    client_rate_limits: Mapping[str, float] = field(default_factory=dict)
    target_limits: Mapping[str, TargetDispatchLimit] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _positive_integer(self.global_concurrency, "global_concurrency")
        _positive_integer(self.lease_seconds, "lease_seconds")
        _positive_rate(self.scan_interval_seconds, "scan_interval_seconds")
        _positive_rate(self.shutdown_grace_seconds, "shutdown_grace_seconds")
        rates = dict(self.client_rate_limits)
        targets = dict(self.target_limits)
        for identifier, rate in rates.items():
            _valid_identifier(identifier)
            _positive_rate(rate, "client rate_per_second")
        for identifier in targets:
            _valid_identifier(identifier)
        object.__setattr__(self, "client_rate_limits", MappingProxyType(rates))
        object.__setattr__(self, "target_limits", MappingProxyType(targets))


def _positive_integer(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueConstraintError(f"{name} must be a positive integer")


def _positive_rate(value: float, name: str) -> None:
    if not isfinite(value) or value <= 0:
        raise ValueConstraintError(f"{name} must be finite and positive")


def _valid_identifier(value: str) -> None:
    if _IDENTIFIER.fullmatch(value) is None:
        raise ValueConstraintError("dispatch limit id must be a valid identifier")
