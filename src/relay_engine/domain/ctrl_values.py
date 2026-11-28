from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated, Literal, assert_never
from unicodedata import category

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import FileIdentity, ProcessIdentity


def _version(value: int) -> Literal[1]:
    if type(value) is not int or value != 1:
        raise ValueConstraintError('controller version must be integer 1')
    return 1


def local_path(value: str) -> str:
    path = PurePosixPath(value)
    if (not value.startswith('/') or value.startswith('//') or str(path) != value
            or '..' in path.parts or '://' in value
            or any(category(char).startswith('C') for char in value)):
        raise ValueConstraintError('controller path must be a canonical local absolute reference')
    return value


type LocalPath = Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(local_path)]
type Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]
type Measurement = Annotated[int, Field(ge=0, le=2**63 - 1)]
type WaitSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
type Version = Annotated[Literal[1], BeforeValidator(_version)]
type CtrlPhase = Literal[
    'prepared', 'registering', 'starting', 'running', 'stopping', 'exited',
    'interrupted', 'unknown',
]
type Operation = Literal['start', 'stop', 'reload', 'recover', 'attached']
type LockKind = Literal['controller', 'history', 'reservation']
type ErrorCategory = Literal['ownership', 'workspace', 'record', 'publication', 'lock', 'binding']


def _file_identity(value: FileIdentity) -> FileIdentity:
    if max(value.device, value.inode) > 2**63 - 1:
        raise ValueConstraintError('controller file identity exceeds supported bounds')
    return value


def _process_identity(value: ProcessIdentity) -> ProcessIdentity:
    if len(value.boot_id) > 128 or max(value.pid, value.start_ticks) > 2**63 - 1:
        raise ValueConstraintError('controller process identity exceeds supported bounds')
    _file_identity(value.pid_namespace)
    _file_identity(value.time_namespace)
    return value


type RecordedFileIdentity = Annotated[FileIdentity, AfterValidator(_file_identity)]
type RecordedProcessIdentity = Annotated[ProcessIdentity, AfterValidator(_process_identity)]


class CtrlValue(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra='forbid', validate_default=True,
        hide_input_in_errors=True, revalidate_instances='always',
    )


class WorkspaceBinding(CtrlValue):
    path: LocalPath
    identity: RecordedFileIdentity


class EnvironmentCredentials(CtrlValue):
    mode: Literal['environment'] = 'environment'


class FileCredentials(CtrlValue):
    mode: Literal['file'] = 'file'
    path: LocalPath


type CredentialSelection = Annotated[
    EnvironmentCredentials | FileCredentials, Field(discriminator='mode'),
]


@dataclass(slots=True)
class CtrlError(Exception):
    """Mutable for traceback restoration; formatting never includes OS or record input."""

    category: ErrorCategory

    def __str__(self) -> str:
        match self.category:
            case 'ownership' | 'workspace' | 'record' | 'publication' | 'lock' | 'binding':
                return f'controller operation failed: {self.category}'
            case unreachable:
                assert_never(unreachable)


@dataclass(frozen=True, slots=True)
class CtrlBusy:
    kind: LockKind

    def __str__(self) -> str:
        return f'controller busy: {self.kind}'
