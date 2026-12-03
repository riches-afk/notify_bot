import os
from pathlib import Path

from relay_engine.domain.ctrl_diagnostics import FilesystemDetail
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.database_binding import DatabaseBinding
from relay_engine.infrastructure.ctrl_fs_diagnostics import display_resource, filesystem_error
from relay_engine.infrastructure.ctrl_security import check_metadata, workspace_directory
from relay_engine.infrastructure.runtime_files import file_identity


def _relative(path: Path) -> str | None:
    try:
        return str(path.relative_to(Path.cwd()))
    except (OSError, ValueError):
        return None


def inspect_database_binding(database: Path) -> DatabaseBinding:
    path = Path(os.path.abspath(database))
    resource = display_resource('database_directory', _relative(path.parent))
    try:
        with workspace_directory(path.parent, resource) as parent:
            try:
                identity = file_identity(os.fstat(parent))
            except OSError as error:
                raise filesystem_error(resource, 'stat', error=error, category='binding') from None
            resource = display_resource('database', _relative(path))
            try:
                info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            except OSError as error:
                raise filesystem_error(resource, 'stat', error=error, category='binding') from None
            else:
                check_metadata(info, resource, private=False)
                existing = file_identity(info)
    except CtrlError as error:
        error.category = 'binding'
        raise
    return DatabaseBinding(path, identity, existing)


def verify_database_binding(database: Path, expected: DatabaseBinding) -> None:
    if inspect_database_binding(database) != expected:
        raise filesystem_error(display_resource('database', _relative(database.absolute())), 'stat',
                               FilesystemDetail(code='path_changed'), category='binding')
