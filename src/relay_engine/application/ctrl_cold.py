from dataclasses import dataclass
from pathlib import Path
from typing import Final

from relay_engine.application.ctrl_commands import CommandParsers
from relay_engine.application.ctrl_forwarding import (
    SessionSelection,
    forward_arguments,
    selected_defaults,
)
from relay_engine.application.ctrl_settings import read_settings
from relay_engine.application.ctrl_syntax import local_arguments, safely_validate
from relay_engine.domain.ctrl_commands import Command, ForegroundCommand
from relay_engine.infrastructure.ctrl_files import open_existing_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import run_foreground
from relay_engine.infrastructure.ctrl_security import workspace_directory

COLD_COMMANDS: Final = frozenset({
    ('status',), ('health',), ('queue', 'list'), ('dlq', 'list'), ('dlq', 'show'),
    ('config', 'check'), ('matrix', 'lsid'),
})


@dataclass(frozen=True, slots=True)
class ColdCommands:
    """Forward cold commands without controller mutation or operation admission."""

    workspace: Path
    parsers: CommandParsers
    selection: SessionSelection

    def execute(self, command: Command, argv: tuple[str, ...]) -> int:
        arguments = local_arguments(command, argv)
        defaults = self.selection
        if arguments.config is None and defaults.config is None:
            with open_existing_ctrl_files(self.workspace) as files:
                if files is not None:
                    defaults = selected_defaults(read_settings(files), defaults)
        forwarded = forward_arguments(command, argv, defaults)
        safely_validate(self.parsers.legacy, forwarded)
        workspace = self.workspace.absolute()
        with workspace_directory(workspace):
            return run_foreground(workspace, ForegroundCommand(forwarded))
