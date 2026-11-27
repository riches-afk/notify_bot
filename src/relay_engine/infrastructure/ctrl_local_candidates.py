import os
from dataclasses import dataclass
from io import FileIO
from pathlib import Path
from stat import S_ISREG
from typing import Annotated, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.runtime_files import FILE_FLAGS

MAX_CONFIG_BYTES: Final = 1_048_576
type LocalId = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]+$', max_length=128)]


class _Id(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra='ignore', hide_input_in_errors=True)
    id: LocalId


class _View(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra='ignore', hide_input_in_errors=True)
    clients: list[_Id] = Field(default_factory=list, max_length=1000)
    targets: list[_Id] = Field(default_factory=list, max_length=1000)

    @model_validator(mode='after')
    def unique(self) -> '_View':
        for items in (self.clients, self.targets):
            if len({item.id for item in items}) != len(items):
                raise ValueConstraintError('local candidate IDs must be unique')
        return self


@dataclass(frozen=True, slots=True)
class LocalCandidates:
    """Read ID fields only; do not construct configuration registries or resolve secrets."""

    config_path: Path

    def __call__(self, option: str) -> tuple[str, ...]:
        if option not in ('--client-id', '--target-id'):
            return ()
        try:
            with FileIO(os.open(self.config_path, FILE_FLAGS | os.O_RDONLY)) as stream:
                if not S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return ()
                raw = os.read(stream.fileno(), MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                return ()
            view = _View.model_validate(yaml.safe_load(raw))
        except (OSError, UnicodeError, yaml.YAMLError, ValidationError, RecursionError):
            return ()
        items = view.clients if option == '--client-id' else view.targets
        return tuple(item.id for item in items)
