from pathlib import Path

from relay_engine.application.ctrl_preparation import prepare_start
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlState
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock


def minimal_config(workspace: Path) -> Path:
    path = workspace / 'runtime/config.yaml'
    path.write_text(
        f'schema_version: 1\nstorage: {{sqlite_path: {workspace}/runtime/inbox.db}}\n',
        encoding='utf-8',
    )
    return path


def prepared_launch(files: CtrlFiles, *, database: Path | None = None) -> CtrlIntent:
    path = minimal_config(Path(files.workspace.path))
    if database is not None:
        path.write_text(f'schema_version: 1\nstorage: {{sqlite_path: {database}}}\n')
    intent = prepare_start(files, path)
    with files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.create_launch(intent.launch_id, lock)
        files.write(intent, lock)
        files.write(CtrlState(
            version=1, workspace=files.workspace, launch_id=intent.launch_id,
            operation_id=intent.operation_id, operation='start', phase='registering',
            updated_at_ms=intent.created_at_ms,
        ), lock)
    return intent
