from collections.abc import AsyncGenerator, Iterable

from prompt_toolkit.history import History

from relay_engine.domain.ctrl_history_policy import admitted_history
from relay_engine.infrastructure.ctrl_history import CtrlHistory


class PromptHistory(History):
    """Loaded lazily by the terminal; bound both toolkit cache and public recall memory."""

    def __init__(self, store: CtrlHistory) -> None:
        super().__init__()
        self.store = store
        self.entries = store.read()

    def get_strings(self) -> list[str]:
        return list(self.entries)

    async def load(self) -> AsyncGenerator[str, None]:
        self.entries = self.store.read()
        for line in reversed(self.entries):
            yield line

    def load_history_strings(self) -> Iterable[str]:
        return reversed(self.store.read())

    def append_string(self, string: str) -> None:
        if admitted_history(string) is not None:
            super().append_string(string)

    def store_string(self, string: str) -> None:
        try:
            self.entries = self.store.append(string)
        finally:
            super().__init__()

    def clear(self) -> None:
        self.store.clear()
        self.entries = ()
        super().__init__()
