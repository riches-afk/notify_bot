from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol, assert_never

from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic
from relay_engine.domain.runtime_status import ProcessIdentity

type ProcessErrorCategory = Literal[
    'capability', 'spawn', 'identity', 'exited', 'handle', 'wait', 'signal',
]


@dataclass(slots=True)
class ProcessError(Exception):
    """Mutable for traceback restoration; never formats raw OS errors or child output."""

    category: ProcessErrorCategory
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)

    def __str__(self) -> str:
        match self.category:
            case 'capability' | 'spawn' | 'identity' | 'exited' | 'handle' | 'wait' | 'signal':
                return f'controller process failed: {self.category}'
            case unreachable:
                assert_never(unreachable)


@dataclass(frozen=True, slots=True)
class ProcessExit:
    """Physical exit evidence. None means this controller does not own the wait status."""

    exit_code: int | None


class ChildProcess(Protocol):
    @property
    def pid(self) -> int: ...

    def wait(self, timeout_seconds: float) -> ProcessExit | None: ...


class ProcessHandle(Protocol):
    @property
    def identity(self) -> ProcessIdentity: ...

    def terminate(self) -> bool: ...

    def wait(self, timeout_seconds: float) -> ProcessExit | None: ...


class ProcessController(Protocol):
    def preflight(self) -> None: ...

    def spawn(self, launch_id: str) -> ChildProcess: ...

    def open(self, launch_id: str) -> AbstractContextManager[ProcessHandle]: ...

    def observe_exit(self, launch_id: str) -> ProcessExit | None:
        """Observe a registered launch with a free reservation, without granting signaling."""
        ...

    def reap(self) -> None: ...
