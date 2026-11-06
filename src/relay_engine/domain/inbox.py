from dataclasses import dataclass
from typing import Literal

from relay_engine.domain.errors import ValueConstraintError


@dataclass(frozen=True, slots=True)
class ExternalIdDedup:
    """Normalize IDs with NFC and whitespace trimming; preserve case and source namespaces."""


@dataclass(frozen=True, slots=True)
class ContentWindowDedup:
    """Hash sorted compact UTF-8 content JSON, using fixed receipt-time Unix-ms buckets.

    IDs, attributes and occurrence times are excluded. Identical real events within
    a bucket merge; retransmission across buckets duplicates. This is not strong dedup.
    """

    window_seconds: int

    def __post_init__(self) -> None:
        if self.window_seconds <= 0:
            raise ValueConstraintError("dedup window must be positive")


type DedupPolicy = ExternalIdDedup | ContentWindowDedup


@dataclass(frozen=True, slots=True)
class RoutingSnapshot:
    config_hash: str
    rules_json: str


type StorageErrorCategory = Literal[
    "busy", "full", "io", "corrupt", "integrity", "schema", "snapshot_conflict", "closed",
    "database",
]


class StorageError(Exception):
    def __init__(self, category: StorageErrorCategory) -> None:
        self.category = category
        super().__init__(f"storage operation failed: {category}")
