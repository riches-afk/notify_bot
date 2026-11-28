from dataclasses import dataclass
from pathlib import Path

from relay_engine.domain.runtime_status import FileIdentity


@dataclass(frozen=True, slots=True)
class DatabaseBinding:
    """An existing safe parent and the optional database observed before launch."""

    path: Path
    parent: FileIdentity
    existing: FileIdentity | None
