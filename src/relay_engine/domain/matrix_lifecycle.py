from dataclasses import dataclass
from pathlib import PurePath
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_storage import MatrixClientId, parse_matrix_client_id
from relay_engine.domain.models import JsonValue

type LifecycleClientId = Annotated[MatrixClientId, AfterValidator(parse_matrix_client_id)]
type LifecycleDigest = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]


@dataclass(slots=True)
class MatrixStorageError(Exception):
    reason: Literal['filesystem', 'locked', 'exclusive', 'state', 'binding', 'retired', 'changed']

    def __str__(self) -> str:
        return f'Matrix storage operation failed: {self.reason}'


class MatrixDeletionBinding(BaseModel):
    """Nonsecret retry intent, independent of credentials and YAML entry survival."""

    model_config = ConfigDict(frozen=True, strict=True, extra='forbid', hide_input_in_errors=True)
    client_id: LifecycleClientId
    root_path: str
    config_path: str
    config_digest: LifecycleDigest
    edited_config_digest: LifecycleDigest
    manifest_digest: LifecycleDigest

    @field_validator('root_path', 'config_path')
    @classmethod
    def canonical_path(cls, value: str) -> str:
        path = PurePath(value)
        if (not path.is_absolute() or '..' in path.parts or '\x00' in value
                or value.startswith('//') or str(path) != value):
            raise ValueConstraintError('Matrix lifecycle path must be canonical and absolute')
        return value


class MatrixLifecycleState(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra='forbid', hide_input_in_errors=True)
    version: Literal[1]
    reserved_ids: tuple[LifecycleClientId, ...]
    retired_ids: tuple[LifecycleClientId, ...]
    pending_deletions: tuple[MatrixDeletionBinding, ...]

    @field_validator('version', mode='before')
    @classmethod
    def current_version(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value != 1:
            raise ValueConstraintError('Unsupported Matrix lifecycle format')
        return value

    @model_validator(mode='after')
    def consistent_ids(self) -> Self:
        reserved, retired = set(self.reserved_ids), set(self.retired_ids)
        pending = {item.client_id for item in self.pending_deletions}
        if (len(reserved) != len(self.reserved_ids) or len(retired) != len(self.retired_ids)
                or len(pending) != len(self.pending_deletions) or reserved & retired
                or not pending <= retired):
            raise ValueConstraintError('Inconsistent Matrix lifecycle identities')
        return self
