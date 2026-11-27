import os
from pathlib import Path
from stat import S_IMODE, S_ISREG
from typing import assert_never

from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, local_path
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.runtime_files import parent_directory


def read_settings(files: CtrlFiles) -> CtrlSettings:
    return files.read(CtrlSettings) or CtrlSettings(version=1, workspace=files.workspace)


def select_reference(files: CtrlFiles, path: Path, *, private: bool) -> Path:
    from relay_engine.application.ctrl_preparation import workspace_path

    selected = Path(local_path(str(workspace_path(files, path))))
    try:
        with parent_directory(selected) as directory:
            if private and S_IMODE(os.fstat(directory).st_mode) != 0o700:
                raise CtrlError('ownership')
            descriptor = os.open(
                selected.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=directory,
            )
            try:
                info = os.fstat(descriptor)
                if (not S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (private and (info.st_uid != os.geteuid()
                                         or S_IMODE(info.st_mode) != 0o600))):
                    raise CtrlError('ownership')
            finally:
                os.close(descriptor)
    except (OSError, RuntimeStateError):
        raise CtrlError('ownership') from None
    return selected


def save_selection(files: CtrlFiles, path: Path | None, *, credentials: bool) -> Path | None:
    selected = None if path is None else select_reference(files, path, private=credentials)
    reference = None if selected is None else str(selected)
    with files.lock() as lock:
        match lock:
            case CtrlBusy():
                raise CtrlError('lock')
            case CtrlLock():
                settings = read_settings(files)
                files.write(CtrlSettings(
                    version=1, workspace=settings.workspace,
                    selected_config=settings.selected_config if credentials else reference,
                    selected_credentials=(reference if credentials
                                          else settings.selected_credentials),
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
        'selected_credentials': relative(settings.selected_credentials),
        'start_wait_seconds': settings.start_wait_seconds,
        'stop_wait_seconds': settings.stop_wait_seconds,
    }, ensure_ascii=True)
