from __future__ import annotations

import errno
from collections.abc import Mapping
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    ValidationError,
    model_validator,
)

from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticCode,
    DiagnosticOperation,
    DiagnosticStage,
    FilesystemCode,
    NextAction,
    ObservationCode,
    OsCause,
    ProcessCode,
    RecordCode,
    ResourceKind,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue


def _display_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value or '..' in path.parts:
        raise ValueConstraintError('diagnostic path must be a canonical relative display reference')
    return value


type DisplayPath = Annotated[
    str, Field(min_length=1, max_length=512, pattern=r'^[A-Za-z0-9_./ -]+$'),
    AfterValidator(_display_path),
]
type FileKind = Literal['directory', 'regular', 'symlink', 'other', 'missing']
type Mode = Annotated[int, Field(ge=0, le=0o7777)]
type UserId = Annotated[int, Field(ge=0, le=2**32 - 1)]
type Measurement = Annotated[int, Field(ge=0, le=2**63 - 1)]
type Pid = Annotated[int, Field(gt=0, le=2**31 - 1)]
type ExitCode = Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]


class DiagnosticValue(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra='forbid', validate_default=True,
        hide_input_in_errors=True, revalidate_instances='always',
    )

    @model_validator(mode='wrap')
    @classmethod
    def _safe_validation(
        cls, value: JsonValue | DiagnosticValue | Mapping[str, JsonValue | DiagnosticValue],
        handler: ModelWrapValidatorHandler[Self],
    ) -> Self:
        try:
            return handler(value)
        except ValidationError:
            raise ValueConstraintError('invalid controller diagnostic values') from None


class DiagnosticResource(DiagnosticValue):
    kind: ResourceKind
    path: DisplayPath | None = None


class FilesystemDetail(DiagnosticValue):
    code: FilesystemCode
    expected_kind: FileKind | None = None
    actual_kind: FileKind | None = None
    expected_mode: Mode | None = None
    actual_mode: Mode | None = None
    expected_uid: UserId | None = None
    actual_uid: UserId | None = None
    link_count: Measurement | None = None


class RecordDetail(DiagnosticValue):
    code: RecordCode
    observed_version: Annotated[int, Field(ge=0, le=2**31 - 1)] | None = None
    size_bytes: Measurement | None = None
    limit_bytes: Measurement | None = None


class ProcessDetail(DiagnosticValue):
    code: ProcessCode
    pid: Pid | None = None
    exit_code: ExitCode | None = None
    capability: Literal['pidfd_open', 'pidfd_send_signal', 'procfs'] | None = None


class ObservationDetail(DiagnosticValue):
    code: ObservationCode
    phase: Literal[
        'prepared', 'registering', 'starting', 'running', 'stopping', 'exited',
        'interrupted', 'unknown', 'external',
    ] | None = None
    age_ms: Measurement | None = None
    budget_ms: Measurement | None = None


type DiagnosticDetail = Annotated[
    FilesystemDetail | RecordDetail | ProcessDetail | ObservationDetail,
    Field(discriminator='code'),
]


class ObservedEffects(DiagnosticValue):
    record_replaced: bool | None = None
    durability_confirmed: bool | None = None
    child_spawned: bool | None = None
    signal_sent: bool | None = None
    physical_exit: bool | None = None
    reservation_released: bool | None = None
    settings_written: bool | None = None
    controller_state_written: bool | None = None
    history_written: bool | None = None
    replacement_started: bool | None = None
    previous_stopped: bool | None = None
    stop_request_written: bool | None = None


class CtrlDiagnostic(DiagnosticValue):
    stage: DiagnosticStage
    operation: DiagnosticOperation
    resource: DiagnosticResource
    detail: DiagnosticDetail
    os_cause: OsCause | None = None
    effects: ObservedEffects = Field(default_factory=ObservedEffects)
    next_action: NextAction | None = None

    @property
    def code(self) -> DiagnosticCode:
        return self.detail.code


_OS_CAUSES: Final[Mapping[int, OsCause]] = MappingProxyType({
    errno.EACCES: 'permission_denied', errno.EPERM: 'permission_denied',
    errno.ENOENT: 'not_found', errno.ENOTDIR: 'not_directory', errno.EISDIR: 'is_directory',
    errno.EEXIST: 'already_exists', errno.EROFS: 'read_only', errno.ENOSPC: 'no_space',
    errno.EMFILE: 'too_many_open_files', errno.ENFILE: 'too_many_open_files',
    errno.ELOOP: 'symlink_loop', errno.EBUSY: 'busy', errno.EAGAIN: 'busy',
    errno.EINTR: 'interrupted', errno.ENOSYS: 'unsupported', errno.ENOTSUP: 'unsupported',
    errno.ESRCH: 'process_missing', errno.EIO: 'io_error',
})


def normalize_os_cause(error: OSError) -> OsCause:
    return 'unknown' if error.errno is None else _OS_CAUSES.get(error.errno, 'unknown')
