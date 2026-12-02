from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from relay_engine.application.ctrl_forwarding import hold_idle
from relay_engine.infrastructure.ctrl_files import open_existing_ctrl_files


@contextmanager
def stopped_controller(workspace: Path) -> Iterator[None]:
    """Hold existing controller ownership without reacquiring the wrapper's foreground lease."""
    with open_existing_ctrl_files(workspace) as files:
        if files is None:
            yield
            return
        with hold_idle(files):
            yield
