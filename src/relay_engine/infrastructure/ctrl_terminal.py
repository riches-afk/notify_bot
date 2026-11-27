import sys
from typing import TYPE_CHECKING

from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_completion import CtrlCompletion
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_history import CtrlHistory

if TYPE_CHECKING:
    from relay_engine.infrastructure.ctrl_prompt_history import PromptHistory


class CtrlTerminal:
    """Read one command synchronously; return only after the renderer releases the TTY."""

    def __init__(self, files: CtrlFiles, completion: CtrlCompletion) -> None:
        self.store = CtrlHistory(files)
        self.completion = completion
        self._history: PromptHistory | None = None

    def read_command(self) -> str:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise CtrlError('binding')
        from prompt_toolkit import PromptSession
        from prompt_toolkit.enums import EditingMode

        from relay_engine.infrastructure.ctrl_prompt_bindings import command_bindings, completer
        from relay_engine.infrastructure.ctrl_prompt_history import PromptHistory

        if self._history is None:
            self._history = PromptHistory(self.store)
        session: PromptSession[str] = PromptSession(
            'notify> ', editing_mode=EditingMode.EMACS, history=self._history,
            completer=completer(self.completion), key_bindings=command_bindings(self.completion),
            complete_while_typing=False, enable_history_search=True,
            enable_system_prompt=False, enable_open_in_editor=False, enable_suspend=False,
        )
        try:
            return session.prompt()
        finally:
            session.default_buffer.reset()

    def history_lines(self) -> tuple[str, ...]:
        return self.store.read()

    def confirm(self, prompt: str) -> bool:
        try:
            return input(prompt).strip().casefold() in ('y', 'yes')
        except EOFError:
            return False

    def clear_history(self) -> None:
        if self._history is None:
            self.store.clear()
        else:
            self._history.clear()
