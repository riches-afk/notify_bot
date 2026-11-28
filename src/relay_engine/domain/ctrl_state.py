from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from relay_engine.domain.ctrl_values import (
    CredentialSelection,
    CtrlPhase,
    CtrlValue,
    Identifier,
    LocalPath,
    Measurement,
    Operation,
    RecordedFileIdentity,
    RecordedProcessIdentity,
    Version,
    WaitSeconds,
    WorkspaceBinding,
)
from relay_engine.domain.errors import ValueConstraintError


class CtrlRecord(CtrlValue):
    version: Version
    workspace: WorkspaceBinding


class CtrlSettings(CtrlRecord):
    selected_config: LocalPath | None = None
    selected_credentials: LocalPath | None = None
    start_wait_seconds: WaitSeconds = 30.0
    stop_wait_seconds: WaitSeconds = 60.0


class CtrlState(CtrlRecord):
    launch_id: Identifier
    operation_id: Identifier
    operation: Operation
    phase: CtrlPhase
    updated_at_ms: Measurement
    previous_launch_id: Identifier | None = None
    interrupted_from: CtrlPhase | None = None

    @model_validator(mode='after')
    def interruption_evidence(self) -> Self:
        if (self.phase == 'interrupted') != (self.interrupted_from is not None):
            raise ValueConstraintError('controller interruption requires its original phase')
        if self.interrupted_from == 'interrupted':
            raise ValueConstraintError('controller interrupted phase cannot refer to itself')
        return self


class CtrlIntent(CtrlRecord):
    launch_id: Identifier
    operation_id: Identifier
    mode: Literal['attached', 'detached']
    cwd: LocalPath
    interpreter: LocalPath
    interpreter_identity: RecordedFileIdentity
    config_path: LocalPath
    config_digest: Annotated[str, Field(pattern=r'^[0-9a-f]{64}$', max_length=64)]
    database_path: LocalPath
    database_parent: RecordedFileIdentity
    database_identity: RecordedFileIdentity | None
    credentials: CredentialSelection
    boot_id: Identifier
    created_at_ms: Measurement

    @model_validator(mode='after')
    def fixed_cwd(self) -> Self:
        if self.cwd != self.workspace.path:
            raise ValueConstraintError('controller launch cwd must equal its pinned workspace')
        return self


class ReadinessBinding(CtrlValue):
    run_id: Identifier
    database: RecordedFileIdentity


class CtrlChild(CtrlRecord):
    launch_id: Identifier
    identity: RecordedProcessIdentity
    effective_uid: Measurement
    reservation: RecordedFileIdentity
    status: Literal['registered', 'ready']
    registered_at_ms: Measurement
    readiness: ReadinessBinding | None = None

    @model_validator(mode='after')
    def readiness_evidence(self) -> Self:
        if (self.status == 'ready') != (self.readiness is not None):
            raise ValueConstraintError('controller ready registration requires verified binding')
        return self


class CtrlStopRequest(CtrlRecord):
    launch_id: Identifier
    operation_id: Identifier
    requested_at_ms: Measurement


type ControllerRecord = CtrlSettings | CtrlState | CtrlIntent | CtrlChild | CtrlStopRequest
