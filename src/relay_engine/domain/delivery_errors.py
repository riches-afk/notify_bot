from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, assert_never

type DeliveryErrorCode = Literal[
    "send_transient", "send_rate_limited", "send_permanent", "send_unknown",
    "send_timeout", "send_cancelled", "send_not_started", "lease_expired",
    "secret_missing", "destination_invalid", "snapshot_incompatible",
    "client_unavailable", "client_incompatible",
]

DELIVERY_ERROR_SUMMARIES: Final[Mapping[DeliveryErrorCode, str]] = MappingProxyType({
    "send_transient": "delivery failed temporarily",
    "send_rate_limited": "delivery was rate limited",
    "send_permanent": "delivery failed permanently",
    "send_unknown": "delivery outcome is unknown",
    "send_timeout": "delivery timed out; outcome is unknown",
    "send_cancelled": "delivery was cancelled; outcome is unknown",
    "send_not_started": "delivery was released before sending started",
    "lease_expired": "delivery lease expired; outcome is unknown",
    "secret_missing": "delivery requires an unavailable secret",
    "destination_invalid": "delivery destination is invalid",
    "snapshot_incompatible": "routing snapshot is invalid or incompatible",
    "client_unavailable": "delivery references an unavailable client",
    "client_incompatible": "delivery references an incompatible client",
})


def delivery_error_summary(code: DeliveryErrorCode) -> str:
    return DELIVERY_ERROR_SUMMARIES[code]


def delivery_error_category(
    code: DeliveryErrorCode,
) -> Literal["transient", "rate_limited", "permanent", "unknown"]:
    match code:
        case "send_transient":
            return "transient"
        case "send_rate_limited":
            return "rate_limited"
        case (
            "send_permanent" | "secret_missing" | "destination_invalid"
            | "snapshot_incompatible" | "client_unavailable" | "client_incompatible"
        ):
            return "permanent"
        case (
            "send_unknown" | "send_timeout" | "send_cancelled"
            | "send_not_started" | "lease_expired"
        ):
            return "unknown"
        case unreachable:
            assert_never(unreachable)
