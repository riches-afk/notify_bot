import os
from hashlib import file_digest
from pathlib import Path
from stat import S_ISREG

from relay_engine.domain.ctrl_diagnostics_codes import DiagnosticOperation
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_fs_diagnostics import display_resource, filesystem_error
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, parent_directory


def configuration_digest(path: Path) -> str:
    resource = display_resource('config_file', str(path))
    operation: DiagnosticOperation = 'open'
    try:
        with parent_directory(path) as parent:
            descriptor = os.open(path.name, FILE_FLAGS | os.O_RDONLY, dir_fd=parent)
            with os.fdopen(descriptor, 'rb') as stream:
                operation = 'stat'
                before = os.fstat(stream.fileno())
                if not S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise CtrlError('binding')
                operation = 'read'
                digest = file_digest(stream, 'sha256').hexdigest()
                operation = 'stat'
                after = os.fstat(stream.fileno())
                current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if (not os.path.samestat(before, after)
                        or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                        != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                        or not os.path.samestat(before, current)
                        or after.st_mtime_ns != current.st_mtime_ns
                        or after.st_ctime_ns != current.st_ctime_ns):
                    raise CtrlError('binding')
                operation = 'close'
                return digest
    except OSError as error:
        raise filesystem_error(resource, operation, error=error, category='binding') from None
