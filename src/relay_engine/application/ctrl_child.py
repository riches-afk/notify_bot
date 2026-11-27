import os
import sys
from dataclasses import dataclass
from pathlib import Path
from time import time_ns

from relay_engine.application.ctrl_preparation import credential_path, intended_database
from relay_engine.application.ctrl_readiness import matching_runtime
from relay_engine.application.runtime_hooks import ManagedRuntimeHooks
from relay_engine.domain.ctrl_state import (
    CtrlChild,
    CtrlIntent,
    CtrlState,
    CtrlStopRequest,
    ReadinessBinding,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import RuntimeSnapshot
from relay_engine.infrastructure.config_digest import configuration_digest
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_spawn import inherited_reservation
from relay_engine.infrastructure.database_binding import verify_database_binding
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity


@dataclass(frozen=True, slots=True)
class ManagedChild:
    files: CtrlFiles
    intent: CtrlIntent
    reservation: CtrlLock

    @property
    def matrix_credentials(self) -> Path | None:
        return credential_path(self.intent.credentials)

    @property
    def hooks(self) -> ManagedRuntimeHooks:
        return ManagedRuntimeHooks(intended_database(self.intent), self.register,
                                   self.verify_configuration, self.on_running)

    def verify_configuration(self) -> None:
        if (self.files.read(CtrlIntent, launch_id=self.intent.launch_id) != self.intent
                or configuration_digest(Path(self.intent.config_path))
                != self.intent.config_digest):
            raise CtrlError('binding')

    def register(self) -> bool:
        self.verify_configuration()
        verify_database_binding(Path(self.intent.database_path), intended_database(self.intent))
        if self.files.read(CtrlChild, launch_id=self.intent.launch_id) is not None:
            raise CtrlError('binding')
        self.files.write(CtrlChild(
            version=1, workspace=self.files.workspace, launch_id=self.intent.launch_id,
            identity=process_identity(os.getpid()), effective_uid=os.geteuid(),
            reservation=self.reservation.identity, status='registered',
            registered_at_ms=time_ns() // 1_000_000,
        ), self.reservation)
        return self.files.read(CtrlStopRequest, launch_id=self.intent.launch_id) is not None

    async def on_running(self, snapshot: RuntimeSnapshot) -> None:
        child = self.files.read(CtrlChild, launch_id=self.intent.launch_id)
        if (child is None or child.identity != process_identity(os.getpid())
                or child.effective_uid != os.geteuid()
                or child.reservation != self.reservation.identity
                or snapshot.identity != child.identity):
            raise CtrlError('binding')
        if self.files.read(CtrlStopRequest, launch_id=self.intent.launch_id) is not None:
            return
        runtime = await matching_runtime(self.intent, child, expected=snapshot)
        if runtime is None:
            raise CtrlError('binding')
        binding = ReadinessBinding(run_id=runtime.run_id, database=runtime.database)
        if child.readiness is None:
            self.files.write(CtrlChild(
                version=child.version, workspace=child.workspace, launch_id=child.launch_id,
                identity=child.identity, effective_uid=child.effective_uid,
                reservation=child.reservation, status='ready',
                registered_at_ms=child.registered_at_ms, readiness=binding,
            ), self.reservation)


def prepare_child(workspace: Path, launch_id: str, reservation_fd: int) -> ManagedChild:
    with open_ctrl_files(workspace) as files:
        reservation = inherited_reservation(files, launch_id, reservation_fd)
        intent = files.read(CtrlIntent, launch_id=launch_id)
        state = files.read(CtrlState)
        if (intent is None or state is None or state.launch_id != launch_id
                or intent.mode != 'detached' or intent.cwd != str(Path.cwd())
                or intent.interpreter != sys.executable
                or intent.interpreter_identity != file_identity(os.stat(sys.executable))
                or intent.boot_id != process_identity(os.getpid()).boot_id):
            raise CtrlError('binding')
        child = ManagedChild(files, intent, reservation)
        child.verify_configuration()
        verify_database_binding(Path(intent.database_path), intended_database(intent))
        return child
