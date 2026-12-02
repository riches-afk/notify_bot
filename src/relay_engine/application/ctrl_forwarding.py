from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_syntax import insert_options, option_value
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import Command
from relay_engine.domain.ctrl_state import CtrlChild, CtrlSettings, CtrlState
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_pidfd import physical_exit


@dataclass(frozen=True, slots=True)
class SessionSelection:
    config: Path | None = None


def selected_defaults(settings: CtrlSettings, session: SessionSelection) -> SessionSelection:
    return SessionSelection(
        session.config if session.config is not None else
        None if settings.selected_config is None else Path(settings.selected_config),
    )


def forward_arguments(
    command: Command, argv: tuple[str, ...], defaults: SessionSelection,
) -> tuple[str, ...]:
    forwarded = argv
    if (any('--config' in option.names for option in command.options)
            and option_value(argv, ('-c', '--config')) is None and defaults.config is not None):
        forwarded = insert_options(forwarded, ('--config', str(defaults.config)))
    return forwarded


@contextmanager
def hold_idle(files: CtrlFiles) -> Iterator[None]:
    """Retain controller admission and the exited launch's physical reservation through yield."""
    with files.lock() as lock:
        match lock:
            case CtrlBusy():
                raise CtrlError('lock')
            case CtrlLock():
                state = files.read(CtrlState)
                if state is None:
                    yield
                    return
                match state.phase:
                    case 'exited':
                        with files.lock('reservation', launch_id=state.launch_id) as reservation:
                            match reservation:
                                case CtrlBusy():
                                    raise CtrlError('binding')
                                case CtrlLock():
                                    child = files.read(CtrlChild, launch_id=state.launch_id)
                                    if (child is not None
                                            and child.reservation != reservation.identity):
                                        raise CtrlError('binding')
                                    if child is not None:
                                        try:
                                            exited = physical_exit(child.identity,
                                                                   child.effective_uid)
                                        except ProcessError:
                                            raise CtrlError('binding') from None
                                        if not exited:
                                            raise CtrlError('binding')
                                    yield
                                case unreachable_reservation:
                                    assert_never(unreachable_reservation)
                    case ('prepared' | 'registering' | 'starting' | 'running' | 'stopping' |
                          'interrupted' | 'unknown'):
                        raise CtrlError('binding')
                    case unreachable_phase:
                        assert_never(unreachable_phase)
            case unreachable:
                assert_never(unreachable)


def require_idle(files: CtrlFiles) -> None:
    with hold_idle(files):
        return
