from dataclasses import dataclass
from typing import Literal

type RoutingErrorCode = Literal[
    "processor_input_kind",
    "template_missing_field",
    "processor_failed",
    "plugin_missing",
    "plugin_incompatible",
    "snapshot_missing",
    "snapshot_incompatible",
]


@dataclass(slots=True)
class RoutingError(Exception):
    code: RoutingErrorCode

    def __str__(self) -> str:
        return f"routing failed: {self.code}"


@dataclass(frozen=True, slots=True)
class RoutingFailure:
    code: RoutingErrorCode
