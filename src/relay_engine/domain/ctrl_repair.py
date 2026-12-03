from typing import Literal

from pydantic import Field

from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DisplayPath,
    FileKind,
    Measurement,
    Mode,
    UserId,
)
from relay_engine.domain.ctrl_values import CtrlValue, Identifier, RecordedFileIdentity


class DirectoryBinding(CtrlValue):
    path: DisplayPath
    identity: RecordedFileIdentity


class DatabaseDirectory(CtrlValue):
    path: DisplayPath
    bound_identity: RecordedFileIdentity | None = None
    history_known: bool = False


class MatrixDirectory(CtrlValue):
    path: DisplayPath
    bound_identity: RecordedFileIdentity | None = None
    first_use_authorized: bool = False
    registered_clients: tuple[Identifier, ...] | None = None


class RepairRequest(CtrlValue):
    database: DatabaseDirectory | None = None
    matrix: MatrixDirectory | None = None
    bindings: tuple[DirectoryBinding, ...] = ()
    launch_ids: tuple[Identifier, ...] = ()


class FileEvidence(CtrlValue):
    identity: RecordedFileIdentity
    uid: UserId
    kind: FileKind
    mode: Mode
    links: Measurement
    size: Measurement
    modified_ns: Measurement
    changed_ns: Measurement


class PathObservation(CtrlValue):
    path: DisplayPath
    evidence: FileEvidence | None


class RepairAction(CtrlValue):
    operation: Literal['mkdir', 'chmod', 'create_lock']
    path: DisplayPath
    before: FileEvidence | None
    mode: Mode


class RepairPreview(CtrlValue):
    actions: tuple[RepairAction, ...]
    observations: tuple[PathObservation, ...]
    first_use_initialization: bool


class RepairResult(CtrlValue):
    completed: tuple[RepairAction, ...]
    diagnostic: CtrlDiagnostic | None = None
    bindings: tuple[DirectoryBinding, ...] = Field(default=(), exclude=True, repr=False)
