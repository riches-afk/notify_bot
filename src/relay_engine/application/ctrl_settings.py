import os
from pathlib import Path
from stat import S_ISREG
from typing import assert_never

from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, local_path
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.runtime_files import parent_directory


def read_settings(files: CtrlFiles) -> CtrlSettings:
    return files.read(CtrlSettings) or CtrlSettings(version=2, workspace=files.workspace)


def select_reference(files: CtrlFiles, path: Path) -> Path:
    from relay_engine.application.ctrl_preparation import workspace_path

    selected = Path(local_path(str(workspace_path(files, path))))
    try:
        with parent_directory(selected) as directory:
            descriptor = os.open(
                selected.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=directory,
            )
            try:
                info = os.fstat(descriptor)
                if not S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise CtrlError('ownership')
            finally:
                os.close(descriptor)
    except (OSError, RuntimeStateError):
        raise CtrlError('ownership') from None
    return selected


def save_selection(files: CtrlFiles, path: Path) -> Path:
    selected = select_reference(files, path)
    with files.lock() as lock:
        match lock:
            case CtrlBusy():
                raise CtrlError('lock')
            case CtrlLock():
                settings = read_settings(files)
                files.write(CtrlSettings(
                    version=2, workspace=settings.workspace, selected_config=str(selected),
                    start_wait_seconds=settings.start_wait_seconds,
                    stop_wait_seconds=settings.stop_wait_seconds,
                ), lock)
            case unreachable:
                assert_never(unreachable)
    return selected


def display_settings(settings: CtrlSettings) -> str:
    root = settings.workspace.path
    def relative(path: str | None) -> str | None:
        return None if path is None else os.path.relpath(path, root)

    import json

    return json.dumps({
        'selected_config': relative(settings.selected_config),
        'start_wait_seconds': settings.start_wait_seconds,
        'stop_wait_seconds': settings.stop_wait_seconds,
    }, ensure_ascii=True)
