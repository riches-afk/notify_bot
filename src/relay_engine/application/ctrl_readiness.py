from relay_engine.application.ctrl_preparation import intended_database
from relay_engine.application.operations import read_database_status
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.runtime_status import RuntimeSnapshot
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.database_binding import inspect_database_binding


async def matching_runtime(
    intent: CtrlIntent, child: CtrlChild, *, expected: RuntimeSnapshot | None = None,
) -> RuntimeSnapshot | None:
    binding = intended_database(intent)
    current = inspect_database_binding(binding.path)
    if (current.parent != binding.parent or current.existing is None
            or (binding.existing is not None and current.existing != binding.existing)):
        return None
    try:
        report = await read_database_status(binding.path)
    except StorageError:
        return None
    runtime = report.runtime
    if (not report.healthy or runtime is None or runtime.identity != child.identity
            or runtime.database != current.existing
            or inspect_database_binding(binding.path) != current):
        return None
    if expected is not None and (runtime.run_id != expected.run_id
                                 or runtime.database != expected.database
                                 or runtime.identity != expected.identity):
        return None
    if child.readiness is not None and (runtime.run_id != child.readiness.run_id
                                        or runtime.database != child.readiness.database):
        return None
    return runtime


async def read_start_readiness(
    files: CtrlFiles, processes: ProcessController, launch_id: str,
) -> CtrlChild | None:
    intent = files.read(CtrlIntent, launch_id=launch_id)
    child = files.read(CtrlChild, launch_id=launch_id)
    if intent is None:
        raise CtrlError('record')
    if (child is None or child.readiness is None
            or files.read(CtrlStopRequest, launch_id=launch_id) is not None):
        return None
    with processes.open(launch_id) as handle:
        if (handle.identity != child.identity
                or await matching_runtime(intent, child) is None
                or files.read(CtrlChild, launch_id=launch_id) != child
                or files.read(CtrlStopRequest, launch_id=launch_id) is not None
                or handle.wait(0) is not None):
            return None
    return child
